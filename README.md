# <img src="custom_components/hikvision_doorbell_assistant/brand/icon.png" width="80" height="80" style="vertical-align:middle;"> ﻿# Hikvision Doorbell Assistant

A native Home Assistant integration that turns a compatible Hikvision door station into an Assist satellite. It has been tested with the DS-KD8003.


## Installation

1. Install the repository through HACS as a custom **Integration** repository.
2. Download the integration and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration** and select **Hikvision Doorbell Assistant**.
4. Enter the door-station host, HTTP port, credentials, an Assist pipeline, and an initial greeting.

The integration requires the Home Assistant `assist_pipeline`, `assist_satellite`, and `ffmpeg` integrations, plus `httpx>=0.27`. The selected Assist pipeline must already exist.

## How it works

The integration provides an Assist satellite and a **Start Assist** button. Pressing the button can:

1. play the configured greeting and/or an initial sound;
2. open the door station audio channel;
3. listen for a voice command;
4. send it to the selected Assist pipeline;
5. play the response through the door station.

The greeting, pipeline, and playback options can be changed from **Configure** and the exposed entities. The pipeline selector also lets you change the same pipeline from the Assist settings.

The integration supports pipelines using the built-in Home Assistant conversation agent. The native `assist_satellite.start_conversation` action remains subject to Home Assistant's restrictions for that agent; `assist_satellite.announce` can play text or media independently.

## Entities

New entities use the `hikassist_` prefix, for example:

- `assist_satellite.hikassist_doorbell`;
- `button.hikassist_doorbell_start`;
- `select.hikassist_doorbell_pipeline`;
- `text.hikassist_doorbell_greeting`;
- switches for greeting and startup-sound playback;
- optional number entities for TTS/media output, call, and microphone volume.

The exact entity IDs depend on the configured device name and may be changed by Home Assistant or by the user. Use the IDs shown in your installation.

The greeting text is limited to 255 characters and can also be changed with `text.set_value`:

```yaml
action: text.set_value
target:
  entity_id: text.hikassist_doorbell_greeting
data:
  value: "I'm listening."
```

An empty greeting is silent. The default settings play the greeting but not the startup sound. Settings persist across restarts.

When **Apply controls to start conversation** is enabled, the greeting and sound settings also replace the message/media and pre-announcement of the next `assist_satellite.start_conversation` call. When disabled (the default), that action uses its own parameters. Announcements and `assist_satellite.ask_question` are not modified. The setting applies to the next conversation.

## Audio and media

TTS is rendered by Home Assistant and sent to the door station. For media hosted by Home Assistant, the station must be able to reach the internal media URL or the Supervisor network. External media URLs are not rewritten.

Media is limited to 10 MiB and 60 seconds. `ffmpeg` must be available through the Home Assistant ffmpeg integration.

The integration closes the session used for the greeting/listening phase before opening a new session for the response; it does not reuse the previous speaker connection. Do not use the integration during an active door-station call: opening the ISAPI audio channel may interfere with another call or client.

If the device exposes the relevant capabilities, volume controls are created for output/alerts, calls, and microphone input. These are door-station settings and may affect calls or alerts, not only Assist. It has not been verified whether the output/alert control changes TwoWayAudio TTS on every KD8003 firmware.

## Automation examples

Start Assist from an automation using the button entity:

```yaml
action: button.press
target:
  entity_id: button.hikassist_doorbell_start
```

Set a different greeting before the next conversation:

```yaml
action: text.set_value
target:
  entity_id: text.hikassist_doorbell_greeting
data:
  value: "Please speak."
```

Replace the example entity IDs with those from your Home Assistant instance.

## Network, authentication, and privacy

The integration uses local ISAPI and HTTP Digest authentication. Each request, including speaker setup, performs a fresh Digest handshake. A stale or reused challenge may cause a 401; requests without a new challenge are not retried automatically.

Error logs include the HTTP status, whether authentication and a Digest challenge were present, and available ISAPI status codes. Logs do not include passwords, authentication headers, nonces, session IDs, or complete response bodies.

The selected Assist pipeline may send audio or text to external STT, conversation-agent, or TTS services. Choose providers deliberately. A door station cannot reliably identify the person speaking, so protect sensitive actions with suitable authentication and conditions.

## Device naming and support

New devices use the name reported by the door station; if none is available, the host is used. Existing devices and user-renamed entity IDs are not renamed automatically.

This integration is intended for compatible Hikvision door stations, especially the DS-KD8003. Device behavior, audio capabilities, and volume semantics depend on firmware. Verify the audio path and automation behavior on the target device before relying on it.
