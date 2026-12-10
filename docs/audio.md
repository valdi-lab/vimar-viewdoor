# Outdoor audio: findings and feasible features

These are local measurements made on 10 December 2026, on one monitor. The
Home Assistant integration does not use audio yet: the camera is still
video-only. This page records what the monitor does, so that audio features can
be built on verified behaviour rather than guesses.

## Summary

- **The plain preview is silent.** The video preview that the HA camera opens
  carries an audio track, but the outdoor microphone is off: every sample is
  digital silence.
- **Listening works with a talk session.** Opening the talk session used by the
  View Door app turns the outdoor microphone on. Real outdoor sound then
  arrives in the same preview audio track, from the first second.
- **Speaking works.** Audio sent over the talk session is played by the outdoor
  panel's loudspeaker. Test beeps were heard outside, and they also came back
  through the panel's microphone.
- **The panel is half-duplex.** While it plays audio from us, and for about one
  second afterwards, its microphone is muted. The round trip from sending to
  hearing the echo is about 0.3 s.
- **The indoor monitor shows it.** During a talk session it displays the same
  icon as when the View Door app is in a conversation: a phone, sound waves and
  a monitor.
- **The camera bridge can carry the sound, with one fix.** `quii-helper` 0.9.0
  can add the audio track to the camera's RTSP stream. On this monitor that
  works only after correcting the channel count the monitor declares. Without
  the fix, the whole camera stream stops.

## Test setup

| Item | Value |
| --- | --- |
| Indoor monitor | IDS9457AW Wi-Fi monitor |
| Firmware | `V100.R001.A344.00.G0078.B003` |
| Camera selection | Channel 1, stream 2 (the HA default) |
| Library | `quii-helper` 0.2.0 for sections 1–4 and 0.9.0 for section 5 (the integration now uses 0.9.0), LAN only, no vendor cloud |
| Talk session code | [`examples/local_preview/talk.py`](../examples/local_preview/talk.py), unchanged |

The measurements used short local probe scripts, which are not part of this
repository. They reused the integration's `backend.py` for authentication and
the preview, and the test app's `talk.py` for the talk session. The device
password was typed at runtime; passwords, auth codes and stream keys were never
logged. The HA camera and the View Door app were closed during each run,
because the monitor serves only one preview at a time.

Each probe decoded the G.711 audio and measured, per 40 ms frame:

- the level (RMS);
- whether the frame was digital silence;
- for the speech test, the energy at 1000 Hz compared with 700 and 1300 Hz.

It also saved the received audio as a WAV file, so the results could be checked
by ear.

## 1. The plain preview carries silent audio

With only the preview open, the monitor sends an audio track next to the video:

| Property | Value |
| --- | --- |
| Frame type | CPacket marker `0xE3` |
| Codec | 4, G.711 A-law (in `quii-helper` 0.2.0 the sample rate is read from the field named `width`) |
| Sample rate | 8000 Hz, mono |
| Frame size | 320 bytes (40 ms), about 25 frames per second |
| Start | about 2.4 s after the preview opens |

In two 20 s runs with steady street noise outside, all 440–441 frames of each
run contained only the bytes `0x55` and `0xD5`. In A-law, both decode to a sample
value of ±8, which is digital silence. The outdoor microphone is therefore off
during a plain preview.

For comparison,
[quii-helper's compatibility notes](https://github.com/xaer981/quii-helper/blob/main/COMPATIBILITY.md)
report a Vimar K40955 whose preview delivered no audio frames at all.

## 2. A talk session turns the outdoor microphone on

The talk session is a separate TCP connection to port 34567. It uses the
encrypted framing of the preview (crypto mode 2), the path
`/talk/idc=65535&ap=2` and the stream key from `get.device.streamkey`. The
sequence below is the one in `talk.py`, which its header says was derived from
View Door for Android 2.2.11. Every step was accepted:

| Step | Sent | Monitor reply |
| --- | --- | --- |
| Setup | `0xA9` in clear, byte 9 = 2 | Status 0, crypto mode 2, byte 11 = 1 |
| Open audio session | Type 11, channel 65535 | Status 0, codec mask `0x0003` |
| Enable talk direction | Type 12, enable 1, codec profile 0, 8000 Hz | Status 0 |
| Enable listen direction | Type 13, enable 1 | Status 0 |
| Route received audio to the preview | Type 13, enable 0 | Status 0 |
| Keepalive, every 4 s | Type 0 | Type 0 |
| Close | Type 12 and type 13, enable 0 | Not read; the connection is closed |

To keep the session open, `talk.py` sends audio continuously. When nobody is
talking it sends silence: A-law frames of 512 samples (64 ms) in media packets
of type `0xA2`. Each packet body is an 8-byte prefix (`0xF0010000`, 14, 2,
length) followed by the samples. The 32-byte header and the first 32 body bytes
are encrypted; the rest is sent in clear.

Results of two runs, each with 5 s of preview only, then 20 s with the talk
session open:

| | Preview only | Talk session open |
| --- | --- | --- |
| Audio frames | 63–65 | 503–504 |
| Frames with sound (peak above ±8) | 0 | 399–418 |
| Distinct byte values | 2 | 215–225 |
| Level (RMS), median / maximum | 8 / 8 | 234–304 / 4851–7241 |

Sound started in the first second after the session opened. The recordings
contain street noise and a voice.

On the talk connection itself the monitor sent nothing except the replies to
the keepalives: all outdoor audio arrives in the preview's audio track.

## 3. Audio sent over the talk session reaches the loudspeaker

The speech test sent five 1000 Hz beeps, each 1.024 s long at 30 % of full
scale, at 3, 7, 11, 19 and 23 s after the talk session opened. Between the
beeps it sent silence. It then looked for the beeps in the audio coming back
from the panel's microphone.

| Beep | 1 kHz energy ratio, during beep | Ratio in the pauses |
| --- | --- | --- |
| 1 | 73 | 0.26 |
| 2 | 1471 | 0.26 |
| 3 | 733 | 0.26 |
| 4 | 8346 | 0.26 |
| 5 | 6922 | 0.26 |

- Every beep came back, with an overall contrast of about 6800 times. On the
  two earlier recordings, where no beep was sent, the same detector never
  exceeded 6 times, across 296 sliding test schedules.
- The best alignment gave a round trip of about 0.32 s.
- The beeps were also heard from a balcony. This confirms that the loudspeaker
  plays the audio; the return could otherwise have been an electrical echo on
  the line.
- The return level fell to about 14–140 RMS during the beeps, against a median
  of 259 in the pauses. After three of the five beeps it dropped to, or close
  to, digital silence for about one second. The panel behaves like a
  voice-switched, half-duplex intercom: only one side is heard at a time.

## 4. Other observations

- **One preview at a time.** A second preview is refused with
  `LAN TCP play rejected with status 11` while the HA camera relay or the
  View Door app holds one. After the HA camera view is closed, the monitor is
  usually free again within 30–40 s.
- **Preview and talk together.** A preview and a talk session can be open at
  the same time.
- **Main stream.** With stream 1 the preview failed at once with
  `invalid LAN TCP packet type` in `quii-helper` 0.2.0. HA uses stream 2, and
  this was not investigated further.
- **Codec mask.** The talk session reported `0x0003`. Bit 0 is the A-law
  profile that was used; bit 1 is probably mu-law, which was not tested.
- **Quiet stretch.** In both listening runs, seconds 15–17 of the talk session
  were nearly silent, although only silence was being sent. The beep run did
  not show this, and the cause is unknown. Section 5 found similar short
  stretches of exact digital silence.

## 5. Audio through the camera's RTSP bridge

The integration's camera is a local RTSP bridge: `quii-helper` reads the
preview and serves it to HA. Since 0.9.0, `serve_rtsp(audio=True)` can add the
preview's G.711 track to it. The integration does not enable this. This
section records one test on the monitor, for documentation only.

### Why enabling it is not enough

This part comes from the `quii-helper` 0.9.0 source and was reproduced offline
with its real classes, not on the monitor:

- **The channel count.** Every audio frame from this monitor declares 0
  channels (byte `0x0F` of the CPacket header). `quii-helper` 0.9.0 accepts
  RTSP audio only as G.711 at 8000 Hz with exactly 1 channel.
- **The whole stream stops.** The audio frame is rejected inside the thread
  that also produces the video, so the camera stream stops with it. A
  simulated monitor that declared 0 channels stopped the real 0.9.0
  `CameraRtspStream` at its first audio frame, with
  `audio sample rate and channels must be positive`. Passing `audio=True` alone
  would therefore break the HA camera.
- **The monitor's clock.** With audio on, the bridge also times the video with
  the date and milliseconds in each frame, instead of its own counter. A value
  it cannot parse would stop the stream too. This had never been tried on the
  monitor before this test.

### Test on the monitor

The probe changed one thing in `quii-helper`. At the point where it turns
audio frames into RTSP audio, a small wrapper rewrote the channel count from 0
to 1 and measured the sound going in. The probe then:

1. started the bridge with `audio=True`;
2. recorded it with FFmpeg over RTSP/TCP for 23 s, as a viewer would: video
   copied as it was, audio decoded to a WAV file;
3. opened the talk session after 8 s and kept it open, sending silence;
4. after the recording, closed the talk session while the preview stayed open,
   and watched the bridge for 5 s;
5. closed the bridge and opened a new preview.

| Check | Result |
| --- | --- |
| Bridge ready (H.264 keyframe and audio format) | 2.4 s after start |
| Tracks seen by FFmpeg | H.264 Main, 480×280, 25 fps; G.711 A-law (PCMA), 8000 Hz, mono |
| Monitor's clock | Accepted for video and audio; no value refused |
| Bridge during the recording | Running throughout, no error |
| Recorded file | 23.0 s of video (575 frames) and 23.0 s of audio, without gaps |
| Before the talk session | Digital silence, entering the bridge and in the file |
| With the talk session open | Sound in 77 % of the 40 ms blocks entering the bridge and 80 % in the file, same peak (12032 of 32767) |
| Sound after the talk session opened | Within about 0.2 s, in the file too |
| Talk session closed, preview kept open | The bridge kept running; the audio went back to digital silence |
| New preview after the bridge closed | Accepted at once |

Other observations:

- **Silent stretches.** While the talk session was open, the sound had eight
  stretches of exact digital silence, 0.1–0.9 s each and about 20 % of the
  time in all. They were the same on both sides of the bridge, so they come
  from the monitor, not the bridge. A noise gate in the panel is likely: the
  street was quiet at night.
- **Clock.** The monitor's clock was about 4 s behind the computer's. The
  bridge uses it only to space frames, so this did not matter.
- **Not measured.** Lip sync was not measured. `quii-helper` 0.9.0 notes that
  it does not send RTCP sender reports yet, so players may drift. Playback in
  HA itself was not tested: only FFmpeg was used as the viewer.

## Still unverified

- A talk session without a preview open. Every test had a preview open first.
- What happens if someone rings while a talk session is open.
- How the talk session interacts with the View Door app, or with a call being
  answered on the indoor monitor.
- Sessions longer than about 30 s. The test app limits itself to two minutes.
- Intelligibility of real speech sent to the panel. Only beeps were sent.
- The standalone test app's browser interface. Its `talk.py` sequence is what
  the probes used, but the app itself was not run in these tests.
- Playback of the bridge's audio in HA, through go2rtc and WebRTC, and lip
  sync with the video.

## Feasible features

These findings make three Home Assistant features possible. None of them is
implemented yet. All of them share some constraints:

- they open the monitor's talk session;
- while the session is open, the indoor monitor shows the conversation icon;
- the session should be as short as possible and always closed afterwards.

### 1. Announcements at the door

An "outdoor speaker" in HA that plays a message at the door, for example from
an automation when the doorbell rings and nobody is home:

1. a `media_player` entity receives the audio: a TTS message or a media file;
2. FFmpeg converts it to 8000 Hz mono 16-bit PCM;
3. the integration opens the talk session and sends 64 ms A-law blocks in real
   time, with keepalives;
4. it closes the session when playback ends.

This is the most self-contained feature. It uses only the verified speech path
and does not touch the camera. The open question is whether a preview must be
open alongside the talk session.

### 2. Listening from HA

A control, such as a switch, that opens the talk session on demand, sends
silence to keep it open, and closes it after a maximum time. The outdoor sound
then arrives in the preview's audio track. To reach the HA frontend:

- **The camera bridge can carry it.** With `quii-helper` 0.9.0 and the
  channel-count fix, the bridge delivered the outdoor sound next to the video
  (section 5). The fix would belong in `quii-helper`, so that it accepts G.711
  frames that declare 0 channels as mono. Doing it inside the integration
  would mean replacing a private part of the library.
- **Silent until listening.** Without the talk session the track is digital
  silence. The camera could carry audio only while listening, or carry a
  silent track the rest of the time. Turning audio on and off restarts the
  stream, so viewers would reconnect.
- **The HA player drops this audio.** HA's HLS stream keeps only AAC and MP3
  audio, so the G.711 track is lost there. It can be played over WebRTC through
  go2rtc, which accepts PCMA, or after transcoding to AAC.

### 3. Live two-way conversation from HA

Talking from the HA app through the phone's microphone, and listening in the
same talk session. Both directions are verified, but HA has no standard way to send a
browser microphone to a proprietary protocol like this one. It needs a custom
card, or a custom WebSocket endpoint, that streams microphone audio to the
integration. Because the panel is half-duplex with about 0.3 s of round trip,
the conversation would work like a classic intercom. This is the largest of
the three and builds on the first two.
