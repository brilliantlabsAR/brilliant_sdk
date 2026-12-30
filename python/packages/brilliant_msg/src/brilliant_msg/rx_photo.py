import asyncio
import concurrent.futures
import logging
from typing import Dict, List, Optional
import PIL.Image as Image
import io
from brilliant_msg import BrilliantMsg
from brilliant_msg._event_loop import event_loop

logging.basicConfig()
_log = logging.getLogger("RxPhoto")

# Length of the JPEG header that Frame sends, and leaves out of raw images
_JPEG_HEADER_LENGTH = 623


def _jpeg_header(image: bytes) -> Optional[bytes]:
    """
    The header of a complete JPEG image, or None if it can't be used for raw images:
    its segments must run unbroken to the start of the scan data, exactly where a raw
    image begins. Halo's header is 629 bytes, and Halo doesn't send headerless JPEGs.
    """
    header = image[:_JPEG_HEADER_LENGTH]
    if len(header) < _JPEG_HEADER_LENGTH or header[:2] != b"\xff\xd8":
        return None

    pos = 2
    while pos + 4 <= _JPEG_HEADER_LENGTH and header[pos] == 0xFF:
        marker = header[pos + 1]
        pos += 2 + int.from_bytes(header[pos + 2:pos + 4], "big")
        if marker == 0xDA:  # start of scan, the last segment of the header
            return header if pos == _JPEG_HEADER_LENGTH else None
    return None

class RxPhoto:
    # Static storage for JPEG headers
    _jpeg_header_map: Dict[str, bytes] = {}

    def __init__(
        self,
        non_final_chunk_flag: int = 0x07,
        final_chunk_flag: int = 0x08,
        upright: bool = True,
        is_raw: bool = False,
        quality: Optional[str] = None,  # 'VERY_LOW', 'LOW', 'MEDIUM', 'HIGH', 'VERY_HIGH'
        resolution: Optional[int] = None,  # even number between 100 and 720 inclusive
    ):
        """
        Initialize a photo handler that assembles image chunks into complete JPEG images.

        Args:
            non_final_chunk_flag: Flag indicating a non-final chunk of image data
            final_chunk_flag: Flag indicating the final chunk of image data
            upright: Whether to rotate image -90 degrees to correct for sensor orientation
            is_raw: Whether incoming data will be raw (without JPEG header)
            quality: JPEG quality level
            resolution: Image resolution (must be even number between 100 and 720)
        """
        self.non_final_chunk_flag = non_final_chunk_flag
        self.final_chunk_flag = final_chunk_flag
        self.upright = upright
        self.is_raw = is_raw
        self.quality = quality
        self.resolution = resolution

        self.queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._image_data: List[int] = []
        self._raw_offset: int = 0

    @classmethod
    def has_jpeg_header(cls, quality: str, resolution: int) -> bool:
        """Check if we have a stored JPEG header for the given quality and resolution"""
        return f"{quality}_{resolution}" in cls._jpeg_header_map

    def handle_data(self, data: bytes) -> None:
        """
        Process incoming chunks of image data.

        Args:
            data: Bytes containing image chunk with flag byte prefix
        """
        if not self.queue:
            _log.warning("Received data but queue not initialized - call start() first")
            return

        flag = data[0]
        chunk = data[1:]

        self._image_data.extend(chunk)
        self._raw_offset += len(chunk)

        if flag == self.final_chunk_flag:
            # Take the image and reset now, so that neither a failure to process
            # it nor a photo arriving before it is processed affects the next one
            image_data = bytes(self._image_data)
            self._image_data.clear()
            self._raw_offset = 0

            # Process complete image (thread-safe: the emulator invokes
            # handlers from its Lua thread, where asyncio.create_task would
            # fail silently)
            future = asyncio.run_coroutine_threadsafe(self._process_complete_image(image_data), event_loop(self._loop))
            future.add_done_callback(self._log_processing_error)

    @staticmethod
    def _log_processing_error(future: "concurrent.futures.Future") -> None:
        """Log a failure in _process_complete_image(), which nothing else awaits"""
        if not future.cancelled() and future.exception() is not None:
            exc = future.exception()
            _log.error("Failed to process received image: %s", exc, exc_info=exc)

    async def _process_complete_image(self, image_data: bytes) -> None:
        """Process and queue a complete image once all chunks are received"""
        if self.is_raw:
            # Prepend stored JPEG header for raw images
            key = f"{self.quality}_{self.resolution}"
            if key not in self._jpeg_header_map:
                raise Exception(
                    f"No JPEG header found for quality {self.quality} "
                    f"and resolution {self.resolution} - request full JPEG first"
                )
            final_image = self._jpeg_header_map[key] + image_data
        else:
            final_image = image_data
            # Store JPEG header for future raw images
            if self.quality is not None and self.resolution is not None:
                key = f"{self.quality}_{self.resolution}"
                if key not in self._jpeg_header_map:
                    header = _jpeg_header(final_image)
                    if header is not None:
                        self._jpeg_header_map[key] = header
                    else:
                        _log.debug("Not storing the JPEG header for %s: not a complete %d-byte header",
                                   key, _JPEG_HEADER_LENGTH)

        if self.upright:
            # Rotate image -90 degrees (or 90 degrees counterclockwise, in PIL)
            img = Image.open(io.BytesIO(final_image))
            img = img.transpose(Image.ROTATE_90)
            output = io.BytesIO()
            img.save(output, format='JPEG')
            final_image = output.getvalue()

        await self.queue.put(final_image)

    async def attach(self, frame: BrilliantMsg) -> asyncio.Queue:
        """
        Attach the photo handler to the Frame data response and return a queue that will receive complete images.

        Returns:
            asyncio.Queue that will receive bytes containing complete JPEG images
        """
        if self.is_raw and (self.quality is None or self.resolution is None):
            raise ValueError("Quality and resolution required when handling raw images")

        self.queue = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self._image_data = []
        self._raw_offset = 0

        # subscribe for notifications
        frame.register_data_response_handler(self, [self.non_final_chunk_flag, self.final_chunk_flag], self.handle_data)

        return self.queue

    def detach(self, frame: BrilliantMsg) -> None:
        """Detach the photo handler from the Frame data response and clean up resources"""
        frame.unregister_data_response_handler(self)
        self.queue = None
        self._image_data.clear()
        self._raw_offset = 0