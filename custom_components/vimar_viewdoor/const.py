"""Constants for Vimar View Door."""
DOMAIN = "vimar_viewdoor"
CONF_FINGERPRINT = "certificate_fingerprint"
CONF_CHANNEL = "channel"
CONF_STREAM = "stream"
CONF_SECOND_CHANNEL = "second_channel"  # 0 disables the second camera.
DEFAULT_SECOND_CHANNEL = 0
MAX_SECOND_CHANNEL = 16
# Whether the monitor keeps two live views at once (the tested one does not).
CONF_SIMULTANEOUS = "simultaneous_video"
# Rings are inferred by checking the picture archive; off unless enabled.
CONF_RING_INTERVAL = "ring_interval"  # Seconds between two checks; 0 disables them.
DEFAULT_RING_INTERVAL = 0
MIN_RING_INTERVAL = 5
MAX_RING_INTERVAL = 300
# How often to close idle or dead relays (and drop HA streams bound to them).
RELAY_CHECK_SECONDS = 10
