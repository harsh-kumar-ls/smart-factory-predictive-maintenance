"""Cloud-side streaming consumer (what runs in an Azure Function on IoT Hub events)."""

from smartfactory.cloud.consumer import Detection, StreamingDetector, handle_event_batch

__all__ = ["Detection", "StreamingDetector", "handle_event_batch"]
