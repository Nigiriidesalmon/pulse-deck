import shutil
from typing import Optional


def get_ffmpeg_exe() -> str:
    """
    Resolve an FFmpeg executable on Kali/Linux or Windows.

    Preference:
    1. System ffmpeg on PATH.
    2. imageio-ffmpeg bundled/downloaded binary.
    """
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError(
            "FFmpeg no esta disponible. Instala ffmpeg en el PATH o instala "
            "`imageio-ffmpeg` con pip."
        ) from exc


def get_ffmpeg_location() -> Optional[str]:
    """yt-dlp expects a directory or executable path; returning the exe works."""
    return get_ffmpeg_exe()
