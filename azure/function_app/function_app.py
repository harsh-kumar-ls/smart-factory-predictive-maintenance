"""Azure Functions (Python v2 programming model) stub showing where the detector runs.

Trigger: IoT Hub built-in endpoint (Event Hub-compatible). Deploy with the package
(``pip install smartfactory-pdm``) and the trained ``models/*.joblib`` files in the
Function app. App settings:

* ``IOTHUB_EVENTHUB_CONNECTION`` - Event Hub-compatible connection string of the hub
* ``IOTHUB_EVENTHUB_NAME``       - Event Hub-compatible name
* ``SF_MODEL_DIR``               - directory with per-machine models (default ./models)

This file is a deployment sketch; it is not exercised by the test-suite (the logic it
calls, ``smartfactory.cloud.consumer``, is).
"""

import logging
import os

import azure.functions as func  # provided by the Azure Functions runtime

from smartfactory.cloud.consumer import StreamingDetector, handle_event_batch

app = func.FunctionApp()
_detector = StreamingDetector.from_model_dir(
    os.environ.get("SF_MODEL_DIR", "models"),
    k=int(os.environ.get("SF_ALERT_K", "4")),
    n=int(os.environ.get("SF_ALERT_N", "6")),
)


@app.event_hub_message_trigger(
    arg_name="events",
    event_hub_name="%IOTHUB_EVENTHUB_NAME%",
    connection="IOTHUB_EVENTHUB_CONNECTION",
    cardinality="many",
    consumer_group="analytics",
)
def score_telemetry(events: list[func.EventHubEvent]) -> None:
    alerts = handle_event_batch((e.get_body() for e in events), _detector)
    for alert in alerts:
        # Hook point: create a CMMS work order, send Teams/email, write to Cosmos DB...
        logging.warning("maintenance alert: %s", alert.to_dict())
