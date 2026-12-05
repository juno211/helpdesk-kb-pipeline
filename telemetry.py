"""Step 5: named custom events for Application Insights.

In Azure, the Python worker sets up Azure Monitor OpenTelemetry when the app
setting PYTHON_APPLICATIONINSIGHTS_ENABLE_TELEMETRY is true. A log record that
carries the attribute "microsoft.custom_event.name" is exported to the
customEvents table instead of traces. On your laptop it's just a log line.
"""
import logging

_events = logging.getLogger("helpdesk.events")
_events.setLevel(logging.INFO)      # events are INFO; don't depend on the root level


def track_event(name, **dimensions):
    """Send one custom event. Each keyword becomes a customDimensions field."""
    _events.info(name, extra={"microsoft.custom_event.name": name,
                              **{key: str(value) for key, value in dimensions.items()}})