"""Small previews of images and videos."""

import io
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from app.backends.base import BackendError
from app.core.models import File
from app.core.placement import InsufficientSpaceError
from app.core.vault import Vault, VaultError

logger = logging.getLogger(__name__)

MAX_SIDE = 300
# Larger images get no preview when it has to be made from the copy in Drive.
MAX_FETCH_SIZE = 50 * 1024 * 1024


@dataclass(frozen=True)
class Preview:
    data: bytes
    width: int
    height: int


def add_thumbnail(vault: Vault, file: File, path: Path) -> bool:
    """Create and store a preview of the file, whose content is at `path`.

    A preview is a nicety, so failures are only logged.
    """
    preview = render(path, file.mime_type)
    if preview is None:
        return False
    try:
        vault.store_thumbnail(file, preview.data, preview.width, preview.height)
    except (BackendError, InsufficientSpaceError, VaultError) as error:
        logger.warning("cannot store a thumbnail: %s", error)
        return False
    return True


def add_missing_thumbnail(vault: Vault, file: File) -> bool:
    """Create a preview for an image that was stored without one."""
    if not file.mime_type.startswith("image/") or file.size > MAX_FETCH_SIZE:
        return False
    with tempfile.TemporaryDirectory(prefix="chunkvault-") as folder:
        path = Path(folder) / "image"
        with path.open("wb") as target:
            for block in vault.read(file):
                target.write(block)
        return add_thumbnail(vault, file, path)


def render(path: Path, mime_type: str) -> Preview | None:
    """Return a WebP preview, or None if the file cannot be previewed."""
    try:
        if mime_type.startswith("image/"):
            return _shrink(Image.open(path))
        if mime_type.startswith("video/"):
            frame = _video_frame(path)
            return _shrink(Image.open(io.BytesIO(frame))) if frame else None
    except Exception as error:  # damaged files make Pillow raise almost anything
        logger.warning("cannot create a thumbnail: %s", error)
    return None


def _shrink(image: Image.Image) -> Preview:
    with image:
        image.draft("RGB", (2 * MAX_SIDE, 2 * MAX_SIDE))  # decodes large JPEGs much faster
        upright = ImageOps.exif_transpose(image)
        small = upright.convert("RGBA" if upright.has_transparency_data else "RGB")
        small.thumbnail((MAX_SIDE, MAX_SIDE))
        output = io.BytesIO()
        small.save(output, "WEBP", quality=80)
    return Preview(output.getvalue(), small.width, small.height)


def _video_frame(path: Path) -> bytes | None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    for second in ("1", "0"):  # the very first frame is often black
        command = [ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file"]
        command += ["-ss", second, "-i", str(path), "-frames:v", "1"]
        # "pipe:1" is an output, but ffmpeg applies the whitelist to inputs only.
        command += ["-f", "image2pipe", "-c:v", "png", "pipe:1"]
        frame = subprocess.run(command, capture_output=True, timeout=60, check=False).stdout
        if frame:
            return frame
    return None
