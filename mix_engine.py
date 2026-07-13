from __future__ import annotations

import math
import os
import tempfile
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Mapping, Sequence


TransitionPlanner = Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]
DurationResolver = Callable[[str], float]
TitleResolver = Callable[[str], str]

DEFAULT_RENDER_WINDOW = 2
HARD_MAX_RENDER_TRACKS = 3


@dataclass
class TrackPlan:
    index: int
    path: str
    title: str
    artist: str
    camelot_key: str
    energy: float
    source_bpm: float
    effective_bpm: float
    tempo_ratio: float
    source_duration: float
    output_duration: float
    start_sec: float
    deck: str
    source_start_sec: float = 0.0
    source_end_sec: float = 0.0
    phrase_beats: int = 16

    @property
    def end_sec(self) -> float:
        return self.start_sec + self.output_duration

    def public_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["file"] = os.path.basename(self.path)
        return data


@dataclass
class TransitionPlan:
    index: int
    from_index: int
    to_index: int
    name: str
    reason: str
    fade_beats: float
    duration_sec: float
    start_sec: float
    end_sec: float
    from_deck: str
    to_deck: str
    tempo_matched: bool
    tempo_adjusted: bool = False
    beat_synced: bool = False
    style: str = "blend"
    phrase_beats: int = 16
    mix_out_source_sec: float = 0.0
    cue_in_source_sec: float = 0.0
    skipped_outro_sec: float = 0.0

    def public_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MixProgram:
    tracks: List[TrackPlan]
    transitions: List[TransitionPlan]
    total_duration: float

    def state_at(self, elapsed_sec: float) -> Dict[str, Any]:
        if not self.tracks:
            return {
                "position_sec": 0.0,
                "phase": "idle",
                "current_index": None,
                "next_index": None,
                "current_elapsed_sec": 0.0,
                "remaining_sec": 0.0,
                "transition": None,
            }

        position = max(0.0, min(float(elapsed_sec), self.total_duration))
        current_index = 0
        active_transition = None

        for transition in self.transitions:
            if position < transition.end_sec:
                current_index = transition.from_index
                if position >= transition.start_sec:
                    active_transition = transition
                break
            current_index = transition.to_index

        current = self.tracks[current_index]
        next_index = current_index + 1 if current_index + 1 < len(self.tracks) else None
        current_elapsed = max(0.0, min(current.output_duration, position - current.start_sec))

        if active_transition is not None:
            duration = max(0.001, active_transition.duration_sec)
            progress = max(0.0, min(1.0, (position - active_transition.start_sec) / duration))
            remaining = max(0.0, active_transition.end_sec - position)
            transition_payload = active_transition.public_dict()
            transition_payload.update(
                {
                    "active": True,
                    "progress": progress,
                    "remaining_sec": remaining,
                }
            )
            phase = "transition"
        else:
            upcoming = self.transitions[current_index] if current_index < len(self.transitions) else None
            remaining = (
                max(0.0, upcoming.start_sec - position)
                if upcoming is not None
                else max(0.0, current.end_sec - position)
            )
            transition_payload = upcoming.public_dict() if upcoming is not None else None
            if transition_payload is not None:
                transition_payload.update(
                    {
                        "active": False,
                        "progress": 0.0,
                        "remaining_sec": remaining,
                    }
                )
            phase = "playing" if position < self.total_duration else "ended"

        return {
            "position_sec": position,
            "phase": phase,
            "current_index": current_index,
            "next_index": next_index,
            "current_elapsed_sec": current_elapsed,
            "source_elapsed_sec": current.source_start_sec + current_elapsed * current.tempo_ratio,
            "remaining_sec": remaining,
            "transition": transition_payload,
            "active_deck": current.deck,
            "incoming_deck": self.tracks[next_index].deck if next_index is not None else None,
        }


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _beat_grid(meta: Mapping[str, Any], duration_sec: float) -> List[float]:
    raw_beats = meta.get("beat_times") or []
    if isinstance(raw_beats, str):
        try:
            import json

            raw_beats = json.loads(raw_beats)
        except Exception:
            raw_beats = []

    beats = sorted(
        beat
        for beat in (_safe_float(value, -1.0) for value in raw_beats)
        if 0.0 <= beat < duration_sec
    )
    bpm = _safe_float(meta.get("bpm"))
    if bpm <= 0:
        return beats

    interval = 60.0 / bpm
    anchor = beats[0] if beats and beats[0] <= 8.0 else 0.0
    count = max(1, int((duration_sec - anchor) / interval) + 1)
    return [anchor + index * interval for index in range(count)]


def _phrase_size(path: str) -> int:
    genre = os.path.basename(os.path.dirname(path)).lower()
    if genre in {"dnb", "drum and bass", "drum & bass"}:
        return 32
    return 16


def _cue_in(meta: Mapping[str, Any], duration_sec: float) -> float:
    beats = _beat_grid(meta, duration_sec)
    return beats[0] if beats and beats[0] <= 8.0 else 0.0


def _cue_out(
    meta: Mapping[str, Any],
    duration_sec: float,
    source_start_sec: float,
    fade_beats: float,
    phrase_beats: int,
) -> float:
    beats = _beat_grid(meta, duration_sec)
    if len(beats) < phrase_beats * 3:
        return duration_sec

    tail_beats = phrase_beats
    target_index = max(0, len(beats) - 1 - tail_beats)
    target_index -= target_index % phrase_beats
    cue = beats[target_index]

    bpm = _safe_float(meta.get("bpm"), 120.0)
    minimum_mix_audio = max(30.0, ((fade_beats + phrase_beats) / max(1.0, bpm)) * 60.0)
    if cue - source_start_sec < minimum_mix_audio:
        return duration_sec
    return min(duration_sec, max(source_start_sec + 1.0, cue))


def build_mix_program(
    files: Sequence[str],
    metadata: Mapping[str, Mapping[str, Any]],
    transition_planner: TransitionPlanner,
    duration_resolver: DurationResolver,
    title_resolver: TitleResolver,
    max_tempo_shift: float = 0.06,
) -> MixProgram:
    tracks: List[TrackPlan] = []
    transitions: List[TransitionPlan] = []
    previous_meta: Mapping[str, Any] = {}

    for index, path in enumerate(files):
        meta = metadata.get(path, {})
        source_bpm = max(0.0, _safe_float(meta.get("bpm")))
        source_duration = _safe_float(meta.get("duration_sec"))
        if source_duration <= 0:
            source_duration = _safe_float(duration_resolver(path), 180.0)
        source_duration = max(1.0, source_duration)
        tempo_ratio = 1.0
        requested: Mapping[str, Any] = {}

        if tracks:
            previous = tracks[-1]
            requested = transition_planner(previous_meta, meta)
            candidate_ratio = previous.effective_bpm / source_bpm if source_bpm > 0 else 1.0
            fade_beats = _safe_float(requested.get("fade_beats"), 0.0)
            if fade_beats >= 8.0 and abs(candidate_ratio - 1.0) <= max_tempo_shift:
                tempo_ratio = candidate_ratio

        effective_bpm = source_bpm * tempo_ratio if source_bpm > 0 else 0.0
        source_start_sec = 0.0 if index == 0 else _cue_in(meta, source_duration)
        source_end_sec = source_duration
        output_duration = (source_end_sec - source_start_sec) / max(0.01, tempo_ratio)
        start_sec = 0.0
        phrase_beats = _phrase_size(path)

        track = TrackPlan(
            index=index,
            path=os.path.abspath(path),
            title=str(meta.get("title") or title_resolver(path)),
            artist=str(meta.get("artist") or "Unknown Artist"),
            camelot_key=str(meta.get("camelot_key") or "Unknown"),
            energy=_safe_float(meta.get("energy")),
            source_bpm=source_bpm,
            effective_bpm=effective_bpm,
            tempo_ratio=tempo_ratio,
            source_duration=source_duration,
            output_duration=output_duration,
            start_sec=start_sec,
            deck="A" if index % 2 == 0 else "B",
            source_start_sec=source_start_sec,
            source_end_sec=source_end_sec,
            phrase_beats=phrase_beats,
        )

        if tracks:
            previous = tracks[-1]
            fade_beats = max(0.0, _safe_float(requested.get("fade_beats"), 0.0))
            previous.source_end_sec = _cue_out(
                previous_meta,
                previous.source_duration,
                previous.source_start_sec,
                fade_beats,
                previous.phrase_beats,
            )
            previous.output_duration = (
                previous.source_end_sec - previous.source_start_sec
            ) / max(0.01, previous.tempo_ratio)

            clock_bpm = previous.effective_bpm or track.effective_bpm or 120.0
            requested_duration = (fade_beats / clock_bpm) * 60.0 if fade_beats > 0 else 0.0
            maximum_duration = min(previous.output_duration, track.output_duration) * 0.25
            fade_duration = min(requested_duration, maximum_duration)
            if fade_beats > 0:
                fade_duration = max(0.25, fade_duration)

            track.start_sec = max(0.0, previous.end_sec - fade_duration)
            bpm_delta = abs(previous.effective_bpm - track.effective_bpm)
            beat_synced = (
                previous.effective_bpm > 0
                and track.effective_bpm > 0
                and bpm_delta / previous.effective_bpm <= 0.015
            )
            tempo_adjusted = abs(track.tempo_ratio - 1.0) > 0.0005
            style = str(requested.get("style") or ("bass_swap" if fade_beats >= 16 else "cut"))
            transitions.append(
                TransitionPlan(
                    index=index - 1,
                    from_index=index - 1,
                    to_index=index,
                    name=str(requested.get("name") or "Direct"),
                    reason=str(requested.get("reason") or "No transition analysis"),
                    fade_beats=fade_beats,
                    duration_sec=fade_duration,
                    start_sec=track.start_sec,
                    end_sec=previous.end_sec,
                    from_deck=previous.deck,
                    to_deck=track.deck,
                    tempo_matched=beat_synced,
                    tempo_adjusted=tempo_adjusted,
                    beat_synced=beat_synced,
                    style=style,
                    phrase_beats=previous.phrase_beats,
                    mix_out_source_sec=previous.source_end_sec,
                    cue_in_source_sec=track.source_start_sec,
                    skipped_outro_sec=max(0.0, previous.source_duration - previous.source_end_sec),
                )
            )

        tracks.append(track)
        previous_meta = meta

    total_duration = tracks[-1].end_sec if tracks else 0.0
    return MixProgram(tracks=tracks, transitions=transitions, total_duration=total_duration)


def build_filter_graph(
    program: MixProgram,
    sample_rate: int = 48000,
    normalize_loudness: bool = False,
    realtime: bool = True,
) -> str:
    if not program.tracks:
        raise ValueError("Cannot build an FFmpeg graph without tracks")

    filters: List[str] = []
    incoming_transitions = {transition.to_index: transition for transition in program.transitions}
    outgoing_transitions = {transition.from_index: transition for transition in program.transitions}
    for track in program.tracks:
        source_end = track.source_end_sec or track.source_duration
        chain = (
            f"[{track.index}:a]"
            f"atrim=start={track.source_start_sec:.6f}:end={source_end:.6f},"
            "asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts=stereo"
        )
        if abs(track.tempo_ratio - 1.0) > 0.0005:
            chain += f",atempo={track.tempo_ratio:.8f}"
        if normalize_loudness:
            chain += ",loudnorm=I=-14:LRA=11:TP=-1.5:linear=true"
        chain += f",aresample={sample_rate}"

        incoming = incoming_transitions.get(track.index)
        if incoming and incoming.beat_synced and incoming.duration_sec >= 4.0:
            bass_swap_at = incoming.duration_sec / 2.0
            chain += (
                ",highpass=f=160:p=2"
                f":enable='between(t,0,{bass_swap_at:.6f})'"
            )

        outgoing = outgoing_transitions.get(track.index)
        if outgoing and outgoing.beat_synced and outgoing.duration_sec >= 4.0:
            bass_swap_at = max(0.0, track.output_duration - outgoing.duration_sec / 2.0)
            chain += (
                ",highpass=f=160:p=2"
                f":enable='between(t,{bass_swap_at:.6f},{track.output_duration:.6f})'"
            )

        chain += f",asetpts=PTS-STARTPTS[t{track.index}]"
        filters.append(chain)

    current_label = "t0"
    for transition in program.transitions:
        output_label = f"mix{transition.to_index}"
        if transition.duration_sec > 0:
            filters.append(
                f"[{current_label}][t{transition.to_index}]"
                f"acrossfade=d={transition.duration_sec:.6f}:c1=qsin:c2=qsin"
                f"[{output_label}]"
            )
        else:
            filters.append(
                f"[{current_label}][t{transition.to_index}]"
                f"concat=n=2:v=0:a=1[{output_label}]"
            )
        current_label = output_label

    output_chain = f"[{current_label}]alimiter=limit=0.95:attack=5:release=50"
    if realtime:
        output_chain += ",arealtime"
    output_chain += f",aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts=stereo[out]"
    filters.append(output_chain)
    return ";\n".join(filters)


def write_filter_script(graph: str) -> str:
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        delete=False,
        suffix=".ffgraph",
        encoding="utf-8",
        newline="\n",
    )
    try:
        handle.write(graph)
        return handle.name
    finally:
        handle.close()


def build_ffmpeg_command(
    ffmpeg_exe: str,
    program: MixProgram,
    filter_script_path: str,
    bitrate: str = "192k",
    sample_rate: int = 48000,
    max_tracks: int = DEFAULT_RENDER_WINDOW,
    worker_threads: int = 2,
) -> List[str]:
    safe_limit = max(1, min(int(max_tracks), HARD_MAX_RENDER_TRACKS))
    if len(program.tracks) > safe_limit:
        raise ValueError(
            f"Refusing to open {len(program.tracks)} tracks at once; "
            f"the configured safety limit is {safe_limit}."
        )

    threads = max(1, min(int(worker_threads), 4))
    command = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        "-threads",
        str(threads),
        "-filter_threads",
        str(threads),
        "-filter_complex_threads",
        str(threads),
    ]
    for track in program.tracks:
        command.extend(["-i", track.path])

    command.extend(
        [
            "-filter_complex_script",
            filter_script_path,
            "-map",
            "[out]",
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            bitrate,
            "-ar",
            str(sample_rate),
            "-ac",
            "2",
            "-f",
            "mp3",
            "-write_xing",
            "0",
            "-flush_packets",
            "1",
            "pipe:1",
        ]
    )
    return command
