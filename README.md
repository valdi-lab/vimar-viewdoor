# Vimar View Door for Home Assistant

An experimental local integration for Vimar video door phones that use the
**View Door** mobile app. It provides a Home Assistant camera, buttons to open
the pedestrian and driveway gates, the monitor's picture archive in the Media
panel, and a separate browser-based test app for investigating audio and call
notifications.

Maintained by [@zepedropaixao](https://github.com/zepedropaixao).
This is an independent community project, with no affiliation to Vimar or
Qualvision. It is distinct from integrations for Vimar VIEW, By-me or SIP devices.

> **Early beta:** video has been validated on one monitor. Outdoor listening
> and speech have been verified at the protocol level on one monitor (see
> [audio findings](docs/audio.md)), but Home Assistant has no audio features
> yet. Real incoming-call handling is not confirmed. Do not rely on this release
> to alert you when someone is at the door.

## What works, and what is experimental?

| Feature | Home Assistant integration | Standalone test app |
| --- | --- | --- |
| Local device authentication | Tested, with device certificate pinning | Tested, requires a configured certificate pin |
| Live video | Camera stream source and snapshots tested locally; dashboard/HLS playback still needs validation | Live video tested |
| Outdoor audio | Not implemented; listening through a talk session verified on an IDS9457AW ([findings](docs/audio.md)) | Uses the verified talk-session path; the app's interface was not re-tested |
| Speak to the outdoor panel | Not implemented; test tones verified at the panel ([findings](docs/audio.md)) | Hold-to-talk uses the same path; real speech not yet tested |
| Doorbell rings | Optional, off by default: `ring` event inferred from new archive pictures, a few seconds late; **not yet tested with a real ring** | Not implemented |
| Incoming doorbell calls | Unverified `call_candidate` event during an active camera preview | Unverified candidate display during preview |
| Simulate a call | Not implemented | Silent local UI simulation; the physical bell is not activated |
| Answer, decline or hang up a real device call | Not implemented | Not implemented; opening audio is not a verified answer acknowledgment |
| Door/gate unlocking | Two buttons and two lock entities (pedestrian, driveway), disabled by default; single attempt per command, ported from antnic/ha-vimar-view-door | Not implemented |
| Second camera | Optional, off by default; live video tested on one monitor, one camera at a time | Not implemented |
| Picture archive | Media panel, one folder per day; listing and download tested on an IDS9457AW | Not implemented |

Neither an Android emulator nor the vendor cloud is required for this project's
local camera connection. The standalone test app is optional; it is not part of
the Home Assistant frontend.

## Tested hardware

| Item | Tested configuration |
| --- | --- |
| Kit | Vimar K42955 |
| Indoor monitor | IDS9457AW |
| Firmware | `V100.R001.A344.00.G0078.B003` |
| Camera selection | Channel 1, stream 2 |
| Home Assistant test environment | Core 2026.10.4, Python 3.14.2 |
| Standalone test environment | macOS |

Testing covers local authentication, H.264 reception, JPEG/video decoding and
the HA camera entity's snapshot method. Installation in a continuously running
HA system, dashboard playback, other models and other firmware are not yet
validated. Similar-looking Vimar devices may use different protocols.

## Requirements

- Home Assistant 2026.10 or later, with FFmpeg available to its FFmpeg integration.
- A compatible indoor monitor reachable from the HA host on HTTPS **443** and
  TCP **34567**. A fixed address or DHCP reservation is useful.
- The numeric **View Door device password**. This is not the Wi-Fi password,
  MyVimar account password or a door-unlock code.
- The built-in **Marketplace** (or HACS on older Home Assistant releases) for
  the custom-repository installation method, or access to HA's
  `custom_components` directory for manual installation.

The integration installs `quii-helper==0.9.0` and uses HA's `ffmpeg` and `stream`
integrations. Internet access is needed to download dependencies during setup;
local camera operation does not require a cloud account.

## Install from the Marketplace

Recent Home Assistant releases include a built-in **Marketplace** that
replaces HACS. The 2026.11 release was checked. An existing HACS installation is
migrated to it. This project is installed as a **custom repository**: it is not
listed in the default catalogue. This is how the integration was installed on
the tested setup.

1. Open **Marketplace** in Home Assistant.
2. Connect a GitHub account when asked. The Marketplace needs it to add custom
   repositories and keep them up to date. It only reads public information, and
   you never enter your GitHub password in Home Assistant.
3. Add `https://github.com/zepedropaixao/vimar-viewdoor` as a custom repository
   with category **Integration**.
4. Install **Vimar View Door**, then restart Home Assistant when the repair
   notice asks you to.
5. Continue with the configuration steps below.

### Older releases: install with HACS

On releases without the Marketplace, use HACS. HACS installation and automated
HACS validation still need verification on this beta.

1. Open HACS and choose **Custom repositories** from its menu.
2. Add `https://github.com/zepedropaixao/vimar-viewdoor` with category **Integration**.
3. Find **Vimar View Door**, download it, and restart Home Assistant.
4. Continue with the configuration steps below.

### Manual installation

1. Download or clone this repository.
2. Copy `custom_components/vimar_viewdoor` into the `custom_components` directory
   inside your Home Assistant configuration directory. Create it if needed.
3. Check that the final path is
   `<HA configuration>/custom_components/vimar_viewdoor/manifest.json`.
4. Restart Home Assistant, then configure the integration.

## Configure Home Assistant

1. Open **Settings → Devices & services → Add integration**.
2. Search for **Vimar View Door**.
3. Enter a display name, the indoor monitor's local IP address and its numeric
   View Door device password.
4. Add the camera entity to a dashboard using your preferred camera card.

The first camera uses channel 1 and stream 2. Initial playback can take several
seconds.

## Second camera

For installations with two outdoor cameras the integration can add a **Second
camera** entity. It is **off by default**: set its channel, usually 2, under
**Configure** on the integration entry (0 = off). It cannot be the channel of
the first camera, and it uses stream 2. Saving reloads the integration. After
turning it off, the old entity stays listed as unavailable until you delete it.

Channel 2 was confirmed on one monitor with two outdoor cameras; other monitors
may use a different one. The monitor is contacted on that channel only when the
camera is requested.

The tested monitor serves **only one video at a time**: watching both cameras
together did not work. So by default, while the
second camera is on:

- Previews (dashboard thumbnails, snapshots) never open a video. They show a
  frame from that camera's own running video, otherwise the last frame taken
  from it since Home Assistant loaded the integration, otherwise nothing.
- Opening a camera live is refused with "The other camera is in use" while the
  other one is being watched. The other view is not touched.
- Home Assistant keeps its stream open for about 30 seconds after the last
  viewer leaves (up to about a minute for a very short view), and that stream
  counts as a viewer: wait that long before switching. A camera requested in the
  last 10 seconds is also protected. With **Preload stream** on, a camera is
  always being watched and the other one is always refused.
- WebRTC providers such as go2rtc are not used: live video is HLS.

If you have checked that your monitor handles both videos, turn on **The monitor
handles two videos at once** under **Configure**: previews and live views then
start their own video, and may take it from each other if the monitor cannot do
it. The second camera never uses WebRTC providers. With the second camera off
(channel 0) the first camera behaves as before.

The picture archive and the gate commands do not depend on the second camera:
they keep using the first camera's channel.

On first setup, the integration saves the SHA-256 fingerprint of the certificate
presented by the IP address you supplied. Confirm that address belongs to your
monitor. Later HTTPS connections must present the same certificate before the
integration sends credentials. A changed certificate stops authentication;
verify the device before removing and re-adding the integration to trust a new
certificate.

The internal RTSP relay binds only to `127.0.0.1`. It does not need a published
RTSP port. In a container installation, that loopback address refers to the HA
container itself. The relay starts on demand and closes after it has no viewers
and has been idle for approximately 30 seconds. Watching is not time-limited:
the idle timer only runs once nobody is viewing. Home Assistant keeps its own
stream open for about 30 seconds after the last viewer leaves, so the monitor is
usually free for the View Door app 30-40 seconds after the camera is closed. A
dashboard showing a live thumbnail of the camera keeps the monitor busy.

The monitor serves one live view at a time. If it ends the relay's session (for
example when the View Door app opens its own live view) or stops sending video
for 30 seconds, the relay is closed and Home Assistant discards the stream bound
to it. The next time the camera is opened, a fresh relay is started, so the
integration no longer needs to be reloaded after the app has been used.

## Gate buttons

**Opening is disabled by default.** Enable the buttons or locks you want by hand:
open the monitor's device page, show the disabled entities, open the entity's
settings and switch **Enabled** on. Entities already registered by an earlier
installation of this integration keep their current state: disable them there if
you do not want them.

The commands always use channel 1, also while the second camera is in use.

The integration adds two buttons to the monitor's device: **Open pedestrian
gate** (output 1) and **Open driveway gate** (output 2). The mapping follows the
original installation that verified it; check it on yours with someone watching
the gates.

A press reads the stream key over the pinned HTTPS connection, opens a short
stream session on TCP 34567, sends the vendor's encrypted unlock packet and the
`set.device.opendoor` command, then closes the session. The sequence is ported
byte-for-byte from [antnic/ha-vimar-view-door](https://github.com/antnic/ha-vimar-view-door),
which was physically verified on an IDS9457AW.

- Every press is a **single attempt**: nothing is retried automatically.
- Both buttons share one lock and a 5-second cooldown, so a double tap or an
  automation firing twice does not send two commands.
- If the monitor cannot be reached before the unlock packet is sent, HA reports
  that nothing was sent. If sending is interrupted after that, HA reports that
  the gate may have moved.
- Acknowledgement is not proof of movement; there is no gate position sensor.
- Whether a press works while the camera is being viewed in HA is not yet
  verified. The log records whether a camera relay was active at press time.

The same two outputs are also **lock** entities, **Pedestrian gate** and
**Driveway gate**, as in antnic's integration. They are meant for Apple Home
(HomeKit Bridge) and voice assistants, which handle locks specially, for
example asking to unlock the phone before opening.

- Unlock (or open) sends the same single command as the button, through the
  same lock and cooldown: a lock and a button never send at the same time.
- The state is cosmetic. The output only receives a pulse and the monitor does
  not report the gate position, so after a successful command the lock shows
  *unlocked* for 5 seconds, then *locked* again.
- Locking sends nothing to the monitor; it only resets the displayed state.

## Picture archive

The monitor saves a picture when someone rings. Home Assistant shows them in
**Media → Vimar View Door**, with one folder per day for the last 31 days, as on
the monitor itself.

- A day is read from the monitor only when you open its folder (about 3
  seconds): the monitor searches one day per request, and each request costs it
  a full TLS handshake. Nothing is polled in the background unless
  [ring detection](#ring-detection) is on.
- Each picture is downloaded once over the local stream port (about 0.1 s) and
  then kept in `.storage/vimar_viewdoor/<entry id>/archive`. Cached pictures
  older than 90 days are deleted at startup, and the folder is deleted when the
  integration is removed. They are pictures of people at your door: they are
  included in Home Assistant backups.
- Pictures are downloaded one at a time. If the monitor cannot be reached,
  further downloads fail fast for 20 seconds instead of each waiting for a
  timeout; a picture the monitor refuses fails only itself.
- Times are the monitor's local clock. Nothing is deleted or changed on the
  monitor, and no live view is opened.

The file-mode download is ported from
[xaer981/quii-helper](https://github.com/xaer981/quii-helper) (MIT).

## Ring detection

The monitor saves a picture at every ring, so a new picture can be used as a
doorbell. This is **off by default**: under **Configure**, set the seconds
between two checks (0 = off, otherwise 5 to 300; 10 is a good start). A
**Doorbell** event entity is added, with event type `ring` and
the attributes `picture_time` (the monitor's clock), `channel` (as declared by
the monitor: it may not tell which outdoor panel rang) and `pictures`.

- The monitor is asked for the latest pictures of the day at every
  interval, day and night: two requests of about 0.8 s
  each. No live view is opened. The effect on a live view in progress has not
  been measured.
- A ring is reported with a delay of up to the interval plus a few seconds. Two
  rings between two checks give one event, with `pictures: 2`.
- Any new picture counts as a ring, including one taken for another reason.
- Pictures already there at startup, or found after the monitor did not answer
  for more than a minute (or three intervals), are not reported.
- Days follow Home Assistant's clock: keep the monitor's date and time right.
- If the monitor rejects the password, checks stop and Home Assistant asks for
  the new one.

Do not rely on it as the only alert that someone is at the door.

## Outdoor audio

The HA integration does not handle audio yet, but the monitor's behaviour is now
known. See [audio findings](docs/audio.md) for the measurements, the protocol
sequence and three features they make possible.

- The plain preview that the HA camera opens carries a G.711 A-law audio track
  (8000 Hz) that contains only digital silence.
- Opening the View Door talk session turns the outdoor microphone on. Real
  outdoor sound then arrives in that same audio track.
- Audio sent over the talk session is played by the outdoor loudspeaker. The
  panel is half-duplex, with about 0.3 s of round trip.
- While a talk session is open, the indoor monitor shows the same conversation
  icon as when the View Door app is in a call.

Feasible next steps are announcements at the door (an outdoor speaker for TTS
and audio files), listening from HA, and a live two-way conversation.

## Experimental call events

Home Assistant adds a **Call candidate (experimental)** event entity. Its event
type is `call_candidate`; event data includes `channel` and `verified: false`.
The exact entity ID is assigned by HA.

This observer recognizes a transparent notification that the Android app routes
to `onOtherDoorBellCall`. That name may refer to an additional call rather than
the initial doorbell press. **No physical ring has been captured to confirm it.**
Static capability fields such as `calling` are not interpreted as a live ring.

The observer:

- Reuses an existing camera-preview connection and opens no extra connection.
- Watches only while that preview is running; it is not an always-on subscription.
- Does not send a ring, answer, decline, hang-up or unlock command.
- Does not expose device-supplied household names in event data.

An entity with no events is not evidence that nobody rang. Reliable mobile
notifications and call automations should wait until an actual ring source and
background delivery have been verified.

## Standalone video, audio and call test app

The optional app in [`examples/local_preview`](examples/local_preview) brings
live video, listening, hold-to-talk and call experiments into one local page.
It requires Python 3.12 or later and a local FFmpeg installation.

From the repository root:

```sh
python3 -m venv .venv
.venv/bin/pip install -r examples/local_preview/requirements.txt
cp examples/local_preview/.env.example .env
chmod 600 .env
```

Edit `.env` with your device address, numeric password and verified certificate
fingerprint. Then run:

```sh
.venv/bin/python examples/local_preview/server.py
```

Open the private URL saved in `.local/preview.json`. Keep its access token
private. The server listens only on `127.0.0.1:18766` and is intended for use on
the same computer. Do not expose it directly to the internet.

See the [example app setup guide](examples/local_preview/README.md) for obtaining
a certificate fingerprint and the environment-file fields.

### Controls

| Control | What it does |
| --- | --- |
| Connect camera | Opens the local video preview |
| Enable outdoor audio | Opens the experimental talk/audio session |
| Hold to talk outside | Requests microphone access and sends voice while held |
| Check received audio | Counts incoming signal versus digital silence for 10 seconds |
| Test this Mac's playback | Plays a soft tone on the computer only |
| Preview a call | Displays a silent, simulated call locally; sends no device command |
| Open camera & audio | Opens the preview/audio experiment; does not establish that a real call was answered |
| Dismiss locally | Clears the call display; does not decline a call on the device |
| Disconnect | Closes this app's video/audio connections |

A nonzero audio level can be a click or noise. Digital silence can mean either
a quiet scene or an inactive outdoor microphone. Neither result alone proves
the audio path works. A control heartbeat is sent during the audio experiment
to prevent the talk session expiring while media is being sent.

No audio or video recordings are saved by the test app. The app releases its
connections after two minutes, on Disconnect, when its page is hidden, or on
normal server shutdown. The monitor may allow only one active conversation;
disconnect here before opening View Door on a phone.

## Troubleshooting

**The monitor cannot be reached**

Confirm the indoor monitor's address and that the HA host can reach ports 443
and 34567. Guest Wi-Fi, VLAN rules or wireless client isolation may prevent this.

**Authentication fails**

Check the numeric device password in View Door. Do not use account or Wi-Fi
credentials. The integration does not guess passwords.

**Video works, but audio is silent**

This is expected with the preview alone. The outdoor microphone is off unless a
talk session is open: in the test app, select **Enable outdoor audio**. Test the
computer's local playback separately. See [audio findings](docs/audio.md).

**View Door on the phone cannot connect**

Disconnect the standalone preview and close other viewers. HA's idle RTSP relay
may take about 40 seconds to close after the camera view is closed. Avoid testing with the phone, HA and the
standalone app all connected at once.

**No incoming-call event appears**

Call delivery is unverified, and the experimental observer only sees messages
on an active preview. A future daytime test must capture a real ring and check
whether a separate subscription or vendor-cloud path is needed.

**The certificate changed**

Verify the monitor and address before trusting a replacement certificate. The
integration deliberately stops rather than silently accepting the change.

## Development and validation

```sh
python3 -m venv .venv
.venv/bin/pip install pytest quii-helper==0.9.0
# Home Assistant tests (skipped without it):
.venv/bin/pip install pytest-homeassistant-custom-component
.venv/bin/python -m pytest -q -o asyncio_mode=auto tests
```

The local suite covers channel/stream packet
fields, credential rejection, certificate-change handling, dependency isolation,
malformed call data and observer-failure isolation. Synthetic event tests do not
validate real hardware call delivery. CI is configured for Python 3.12 and 3.14;
a CI configuration is not a claim that hosted checks have already passed.

Since `quii-helper` 0.9.0 the live-open packet already carries View Door's
channel and stream fields, so the integration no longer replaces it. The relay
still reads one private attribute of the library's RTSP handle to notice a dead
producer, so the requirement stays pinned. No global patches to the installed
library are made.

### Remaining work

- Capture a physical button press and identify the initial call event.
- Verify call delivery while no preview is running.
- Identify and validate answer, decline and end-of-call signaling.
- Add HA audio features on the verified talk-session path: announcements at the
  door, listening, then two-way conversation ([findings](docs/audio.md)).
- Verify a talk session without a preview open, and what happens if someone
  rings while one is open.
- Validate installation and dashboard streaming in a running Home Assistant setup.
- Complete Marketplace/HACS validation (both read `hacs.json`) and collect
  compatibility reports for other monitors.

When reporting a problem, include the monitor model, firmware, HA version and a
redacted description of the result. Do not post device passwords, UIDs, stream
keys, browser tokens, private network captures or unredacted diagnostic logs.

## License and dependencies

[MIT](LICENSE). Built on [quii-helper](https://github.com/xaer981/quii-helper),
also MIT licensed. Required third-party notices are retained in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). No vendor application binaries,
credentials, media or artwork are distributed with this project.
