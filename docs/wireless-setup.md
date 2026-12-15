# Use a Reachy Mini Wireless

Run these steps on the Jetson. Reachy receives audio and motion commands
over your network. Nemotron, Hermes and Kokoro run on the Jetson.

You can [check the connection](#1-connect-to-reachy) before installing
anything. Once connected, complete [Jetson setup steps 1 and 2](jetson-setup.md#1-check-the-jetson)
and return here to [install the Wireless SDK](#2-create-a-separate-speech-environment).
[Face tracking](#optional-background-face-tracking) is optional.

## 1. Connect to Reachy

Power on the robot and wait for it to finish booting. For a shared network,
use [Reachy Mini Control](https://github.com/pollen-robotics/reachy_mini/blob/main/docs/source/platforms/reachy_mini/get_started.md)
to join Reachy to your Wi-Fi. Connect the Jetson to that network by Wi-Fi or
Ethernet. Open `http://reachy-mini.local:8000` on the Jetson. If discovery
fails, use the IP address from the router or control app.

If the robot advertises `reachy-mini-ap` and a shared network is unavailable,
use the [hotspot instructions](#direct-hotspot) below. Keep the robot's IP
address for the remaining steps.

### Check the daemon

Set `reachy_host` to the hostname or address you found. The check reads status
without activating the camera, playing audio or moving the robot.

```bash
reachy_host=reachy-mini.local
curl --noproxy '*' -fsS --connect-timeout 3 --max-time 5 \
  "http://$reachy_host:8000/api/daemon/status" | python3 -m json.tool
```

Look for `robot_name: reachy_mini`, `wireless_version: true` and
`state: running`. Both simulation flags should be false and both the daemon
and backend error fields should be null. Motors can be disabled at rest.

Check the version in Reachy Mini Control or the status response. The second
command below reads install metadata on newer robots. Older daemons may
return HTTP 404 for this endpoint.

```bash
curl --noproxy '*' -fsS --max-time 5 "http://$reachy_host:8000/api/media/status" | python3 -m json.tool
curl --noproxy '*' -fsS --max-time 5 "http://$reachy_host:8000/api/update/install-source" | python3 -m json.tool
```

Reachy's speaker needs `available: true`, `released: false` and
`no_media: false`. You can also use a USB speaker on the Jetson.
Close other apps that control the robot's audio or movement.

Choose the SDK that matches the installed daemon.

| Robot daemon | Jetson SDK | Installer option |
| --- | --- | --- |
| **1.9.0** | **1.9.0** | `--sdk-version 1.9.0` |
| **1.11.0** | **1.11.0** | `--sdk-version 1.11.0` (the installer default) |

A robot already running 1.9.0 can use this integration without a robot update.
Mixed pairs and other versions are rejected by preflight. Installing a Jetson
SDK does not change the robot's software.

## 2. Create a separate speech environment

Keep your working USB environment unchanged. The USB installation uses SDK
**1.3.1**. Create a new Wireless GPU environment using **1.9.0 or 1.11.0** to
match the robot, plus a separate CPU-only phonemizer environment.

Use the [JetPack and GPU wheel requirements](speech-setup.md#what-if-my-jetpack-is-different)
for your platform. Keep the GPU speech environment separate from the CPU
phonemizer. The installer checks the platform against the assistant's
pinned manifest.

The commands below configure a **1.9.0 robot**. If you already have a
clean assistant checkout at the revision below, reuse its path. Otherwise
create a separate source checkout:

```bash
mkdir -p "$HOME/src"
git clone https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant.git \
  "$HOME/src/reachy-mini-jetson-assistant-wireless-1.9"
git -C "$HOME/src/reachy-mini-jetson-assistant-wireless-1.9" checkout \
  1afddebb493c9fe935a7ddf0dc77633cdfd93217
```

From the D&D repository, check compatibility first, then install into a **new**
environment directory:

```bash
./speech/scripts/setup-wireless.sh \
  --source "$HOME/src/reachy-mini-jetson-assistant-wireless-1.9" \
  --venv "$HOME/.venvs/reachy-dnd-wireless-1.9" \
  --sdk-version 1.9.0 --check-only

./speech/scripts/setup-wireless.sh \
  --source "$HOME/src/reachy-mini-jetson-assistant-wireless-1.9" \
  --venv "$HOME/.venvs/reachy-dnd-wireless-1.9" \
  --sdk-version 1.9.0
```

For a **1.11.0 robot**, use `--sdk-version 1.11.0` in both commands and choose
another new environment, such as `$HOME/.venvs/reachy-dnd-wireless-1.11`. The
same pinned assistant source can prepare either version. Omitting the option
selects 1.11.0; it does not detect or update the robot.

`--check-only` does not download packages, create an environment, or contact a
robot. The install command can install missing Ubuntu packages with `sudo` and
download Python dependencies and GPU wheels. Use `--skip-system-packages` only
when the assistant's system prerequisites and `python3-dev` are already present.
The script refuses to replace an existing environment. If an install fails,
resolve the reported dependency issue and choose a new directory for the retry.

The helper uses the [1.9.0](../speech/constraints-wireless-1.9.txt)
or [1.11.0](../speech/constraints-wireless.txt) constraints. It installs
PyGObject 3.46.0 for the SDK and restores the verified Jetson GPU wheel
after SDK installation. Do not install CPU `onnxruntime` alongside it.
The installer checks for other dependency errors. The CPU helper uses the
same path as `--venv` with `-phonemizer` appended unless you specify
`--phonemizer-venv`. Both directories must be new.

### Voice files

Follow the [voice and gesture checks](jetson-setup.md#download-and-verify-voice-assets).
For the 1.9.0 example, use these paths in place of the Lite settings.
If you already have verified voice assets, point `assistant_dir` to the
checkout that contains them.

```bash
dnd_demo_dir="$HOME/reachy-dnd-chat"
assistant_dir="$HOME/src/reachy-mini-jetson-assistant-wireless-1.9"
speech_python="$HOME/.venvs/reachy-dnd-wireless-1.9/bin/python"
```

## 3. Select Wireless in the game

[Configure the model and Hermes](jetson-setup.md#5-tell-the-game-where-everything-is)
in `.env`. Use these values for the speech section, replacing the example
hotspot address and paths with your own. Use literal absolute paths.

```dotenv
DND_SPEECH=1
DND_REACHY_MODE=wireless
DND_REACHY_HOST=10.42.0.1
DND_REACHY_PORT=8000
DND_REACHY_SOURCE=/home/jetson/src/reachy-mini-jetson-assistant-wireless-1.9
DND_SPEECH_PYTHON=/home/jetson/.venvs/reachy-dnd-wireless-1.9/bin/python
DND_PHONEMIZER_PYTHON=/home/jetson/.venvs/reachy-dnd-wireless-1.9-phonemizer/bin/python
DND_VOICE=bm_george
DND_VOICE_SPEED=.92
DND_TTS_PROVIDER=cuda
```

For 1.11.0, change both interpreter paths. Set `DND_REACHY_SOURCE` to the
checkout containing the voice files. Use a plain hostname or IP address for
`DND_REACHY_HOST`. The port is a separate setting.

## 4. Start speaking

```bash
python3 scripts/check-setup.py --mode robot
```

Preflight checks the SDK and daemon versions, media, voice files, GPU
provider and selected speaker without moving Reachy. With the speech
worker stopped, [generate a speech sample](speech-setup.md#generate-a-speech-sample).
Choose one launch mode so only one service owns speech and motion.

- For native mode, [start and verify the game](jetson-setup.md#6-start-the-game).
- For OpenShell, use the [session guide](openshell-session.md) to run the
  host bridge with the updated settings.

Choose **Sound** to change the speaker. Changes apply on the next reply.
With Reachy's speaker, the worker uploads a finite WAV and estimates motion
timing from its duration. It tries to remove the uploaded file after playback.
An interruption can leave a `reachy-dnd-*.wav` file on the robot or prevent
a stop request from arriving. With USB playback the Jetson plays audio locally
and the robot still receives motion commands. See [playback and recovery](speech-setup.md#playback-and-recovery).

Check `runtime/speech.log` for `transport: wireless` and `completion: estimated`
when using the robot's speaker. Verify the sound and gestures directly.

## Switch back to Lite USB

Reconnect the Lite and select its separately prepared USB GPU/CPU environments:

```dotenv
DND_REACHY_MODE=usb
DND_REACHY_SOURCE=/home/jetson/src/reachy-mini-jetson-assistant
DND_SPEECH_PYTHON=/home/jetson/reachy-dnd-chat/.venv-speech/bin/python
DND_PHONEMIZER_PYTHON=/home/jetson/reachy-dnd-chat/.venv-speech-phonemizer/bin/python
```

USB mode ignores `DND_REACHY_HOST` and `DND_REACHY_PORT`. Run preflight and restart
the correct speech owner between games. The separate Wireless environment can
remain installed; no downgrade of either environment is needed.

## Optional background face tracking

YuNet runs on the Jetson CPU. The speech worker combines gaze and speaking
gestures through one motor controller. It follows a nearby face without
identifying players. Stale frames hold the last gaze. **New Adventure** cancels
speech while tracking continues. The receiver discards incoming audio before
decoding and stores no video, landmarks or face IDs.

Enable robot media and install the camera dependencies in the Wireless GPU
environment. Replace the 1.9 paths below if you selected another environment.
Keep the verified Jetson ONNX Runtime wheel.

```bash
sudo apt install gstreamer1.0-nice gstreamer1.0-plugins-base \
  gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
  gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0
/home/jetson/.venvs/reachy-dnd-wireless-1.9/bin/python -m pip install \
  -r speech/requirements-tracking.txt
/home/jetson/.venvs/reachy-dnd-wireless-1.9/bin/python \
  speech/scripts/setup-face-tracking.py \
  --model /home/jetson/models/reachy-face/face_detection_yunet_2023mar.onnx
```

The installer downloads exactly 232,589 bytes from a pinned OpenCV model revision
and verifies SHA256
`8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`.
Model loading never downloads weights. Model files stay outside Git. The pinned
[YuNet license](https://huggingface.co/opencv/face_detection_yunet/blob/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/LICENSE)
and copyright are recorded in the [third-party notices](../THIRD-PARTY-NOTICES.md).
Preserve them with any separately distributed detector weights.

Set the following in the host `.env`.

```dotenv
DND_FACE_TRACKING=1
DND_FACE_MODEL_PATH=/home/jetson/models/reachy-face/face_detection_yunet_2023mar.onnx
DND_FACE_FPS=10
DND_FACE_WIDTH=320
```

The supported ranges are 1–10 detections per second and 160–640 pixels
wide. `DND_FACE_CONFIDENCE` defaults to 0.7. Restart the native game between
adventures or restart only the host bridge for OpenShell.

```bash
systemctl --user restart reachy-dnd-openshell-bridge.service
```

Check `runtime/face-tracking.json` for recent timestamps and advancing
frame and detection counters. Review `runtime/speech.log` for startup errors.
Verify tracking during a spoken reply. To disable it, set
`DND_FACE_TRACKING=0` and restart the same service. Controller attribution
is in [NOTICE](../NOTICE).

## Direct hotspot

Keep Ethernet connected for internet and use a spare Wi-Fi adapter for
Reachy. Avoid switching the adapter carrying your only remote session.
Use your Wi-Fi interface in place of `wlan0`. Create the profile once.

```bash
nmcli device status
nmcli device wifi list --rescan yes
reachy_wifi_if=wlan0
sudo nmcli connection add type wifi ifname "$reachy_wifi_if" \
  con-name reachy-dnd-wireless-hotspot ssid reachy-mini-ap \
  wifi-sec.key-mgmt wpa-psk \
  ipv4.method auto ipv4.never-default yes ipv4.ignore-auto-dns yes \
  ipv6.method disabled connection.autoconnect no
```

Use the [hotspot password](https://github.com/pollen-robotics/reachy_mini/blob/main/docs/source/platforms/reachy_mini/reflash_the_rpi_ISO.md#check-that-everything-is-working)
when prompted. When multiple robots advertise the same name, append
`ap ROBOT_BSSID` to the connection command with the intended access point's
address. Reuse the saved profile after a reboot.

```bash
sudo nmcli --ask --wait 30 connection up reachy-dnd-wireless-hotspot
nmcli -f GENERAL.STATE,IP4.ADDRESS,DHCP4.OPTION device show "$reachy_wifi_if"
ip route show default
```

Use `dhcp_server_identifier` as the robot address. Ethernet should still
carry the default route. Check that `ip route get 10.42.0.1` selects Wi-Fi,
substituting your robot address. If the network ranges overlap, use a shared
network. Return to [Check the daemon](#check-the-daemon) with that address.
To disconnect later, run `sudo nmcli connection down reachy-dnd-wireless-hotspot`.

## If something does not work

| What you see | What to check |
| --- | --- |
| No `wifi` interface | The Jetson needs a working Wi-Fi adapter for the hotspot. Use Ethernet to a shared router for the shared network, or configure a supported adapter first. |
| `reachy-mini-ap` is missing | Let the robot finish booting and rescan. It may already be connected to a saved network; try the shared network. Check that Jetson Wi-Fi is enabled. |
| Wi-Fi is off | Enable it in the Jetson network settings, or run `nmcli radio wifi on`, then rescan. |
| The password is rejected | Use the hotspot password, not your home-network password. The factory value is `reachy-mini`; a customized robot may use another. |
| `reachy-mini.local` does not resolve | Use the robot's numeric IP. Local hostname discovery may be unavailable across network segments. |
| The status request times out | Verify the address, power, and network route. On shared networks, check client isolation. On the hotspot, inspect `dhcp_server_identifier`. |
| `Connection refused` | The host may be reachable but its daemon is not listening on port 8000. Check startup/status in Reachy Mini Control. |
| The status says `wireless_version: false` | You reached a Lite/local daemon. Use the Wireless robot's IP, not `localhost` or the Jetson's IP. |
| Media is unavailable or released | Close the app currently using the robot's media and check its daemon settings. An external Jetson USB speaker is also supported. |
| Network checks pass but game preflight reports a version mismatch | Use a matching pair: daemon/SDK 1.9.0 or daemon/SDK 1.11.0. Set `DND_SPEECH_PYTHON` to that separate environment; reconnecting Wi-Fi will not fix a version mismatch. |
| A browser on another computer cannot open `10.42.0.1:8000` | Run the robot checks on the Jetson. Other computers can use the game at the Jetson's LAN address on port 8790 once it is started. |
