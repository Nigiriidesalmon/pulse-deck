import unittest

from pulse_deck.mix_engine import (
    HARD_MAX_RENDER_TRACKS,
    MixProgram,
    TrackPlan,
    build_ffmpeg_command,
    build_filter_graph,
    build_mix_program,
)


def transition_planner(_current, _next):
    return {
        "name": "16-beat blend",
        "fade_beats": 16.0,
        "reason": "test transition",
    }


class MixProgramTests(unittest.TestCase):
    def setUp(self):
        self.files = ["track-a.wav", "track-b.wav"]
        self.metadata = {
            "track-a.wav": {
                "title": "Track A",
                "artist": "Artist A",
                "bpm": 120.0,
                "camelot_key": "8A",
                "energy": 0.2,
                "duration_sec": 100.0,
            },
            "track-b.wav": {
                "title": "Track B",
                "artist": "Artist B",
                "bpm": 124.0,
                "camelot_key": "8A",
                "energy": 0.22,
                "duration_sec": 100.0,
            },
        }
        self.program = build_mix_program(
            self.files,
            self.metadata,
            transition_planner,
            lambda _path: 100.0,
            lambda path: path,
        )

    def test_compatible_tempo_is_matched_without_pitch_shift(self):
        incoming = self.program.tracks[1]
        self.assertAlmostEqual(incoming.effective_bpm, 120.0, places=4)
        self.assertAlmostEqual(incoming.tempo_ratio, 120.0 / 124.0, places=4)
        self.assertTrue(self.program.transitions[0].tempo_matched)

    def test_timeline_reports_active_crossfade(self):
        transition = self.program.transitions[0]
        state = self.program.state_at(transition.start_sec + transition.duration_sec / 2.0)
        self.assertEqual(state["phase"], "transition")
        self.assertAlmostEqual(state["transition"]["progress"], 0.5, places=3)
        self.assertEqual(state["active_deck"], "A")
        self.assertEqual(state["incoming_deck"], "B")

    def test_transition_uses_phrase_cues_before_the_track_end(self):
        outgoing = self.program.tracks[0]
        incoming = self.program.tracks[1]
        transition = self.program.transitions[0]
        self.assertLess(outgoing.source_end_sec, outgoing.source_duration)
        self.assertGreater(transition.skipped_outro_sec, 0.0)
        self.assertEqual(transition.mix_out_source_sec, outgoing.source_end_sec)
        self.assertEqual(transition.cue_in_source_sec, incoming.source_start_sec)
        self.assertTrue(transition.beat_synced)

    def test_filter_graph_contains_bounded_mix_filters(self):
        graph = build_filter_graph(self.program, realtime=True)
        self.assertIn("atrim=start=", graph)
        self.assertIn("atempo=", graph)
        self.assertIn("highpass=f=160", graph)
        self.assertIn("acrossfade=", graph)
        self.assertIn("alimiter=", graph)
        self.assertIn("arealtime", graph)
        self.assertNotIn("loudnorm=", graph)

    def test_command_rejects_more_than_three_inputs(self):
        tracks = [
            TrackPlan(
                index=index,
                path=f"track-{index}.wav",
                title=f"Track {index}",
                artist="Artist",
                camelot_key="8A",
                energy=0.2,
                source_bpm=120.0,
                effective_bpm=120.0,
                tempo_ratio=1.0,
                source_duration=10.0,
                output_duration=10.0,
                start_sec=index * 10.0,
                deck="A" if index % 2 == 0 else "B",
            )
            for index in range(4)
        ]
        program = MixProgram(tracks=tracks, transitions=[], total_duration=40.0)
        with self.assertRaisesRegex(ValueError, "safety limit is 3"):
            build_ffmpeg_command(
                "ffmpeg",
                program,
                "graph.ffgraph",
                max_tracks=HARD_MAX_RENDER_TRACKS + 100,
            )


if __name__ == "__main__":
    unittest.main()
