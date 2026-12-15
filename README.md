# Human Sense Super

**A people radar for a gaming handheld.** Human Sense Super runs on a Lenovo Legion Go S (SteamOS)
and senses people around you three ways:

- **Wi-Fi motion sensing**: it watches how your router's signal ripples to tell when someone moves nearby,
  and roughly which side (front / behind / left / right). No extra hardware needed.
- **Camera AI**: an ESP32-CAM (a ~$10 Wi-Fi camera) plus a YOLOX person detector counts people, reads
  their posture (standing / sitting / **lying down**) and watches for **falls**.
- **Bluetooth**: lists every device nearby, with a "warmer / colder" arrow and distance to help find one.

Everything shows on a neon radar where each person is an animated figure that walks, lies down, or
flashes red after a fall. Put on **AR display glasses** and a heads-up version keeps the middle of your view
clear, with alerts floating at the edges. There's also an Android app (tested on an Anbernic RG477V).

![Demo](docs/demo.gif)

| Wi-Fi presence | Camera counts people | Lying down |
|---|---|---|
| ![](docs/screens/1-wifi-presence.jpg) | ![](docs/screens/2-camera-two-people.jpg) | ![](docs/screens/3-lying-down.jpg) |
| **Fall detected** | **Bluetooth finder** | **Through AR glasses** |
| ![](docs/screens/4-fall-detected.jpg) | ![](docs/screens/5-bluetooth-finder.jpg) | ![](docs/screens/6-glasses-fall-alert.jpg) |

*Screenshots and the demo videos come from the built-in demo mode, with made-up people and devices, not a real camera.*

Videos: **[ad, real hardware (Legion Go S + AR glasses)](docs/human-sense-super-ad.mp4)** · [demo (landscape)](docs/human-sense-super-demo.mp4) · [YouTube Short version](docs/human-sense-super-short.mp4) · [Short on YouTube](https://youtube.com/shorts/JIjnwLaspJQ)

## Try it with no hardware (demo mode)

```bash
python3 demo/demo_server.py
# open http://127.0.0.1:8766                    the app
# open http://127.0.0.1:8766/demo/glasses.html  simulated view through AR glasses
```

The demo plays a 64-second loop: someone walks in (Wi-Fi only), the camera sees two people, one lies down,
someone falls and the alarm goes off, then they get up and leave. Only the Python standard library is needed.

## Real setup (Legion Go S / any Linux PC with Wi-Fi)

```bash
./setup.sh      # private Python with OpenCV + downloads the YOLOX model (Apache-2.0)
./launch.sh     # starts the sensor on http://127.0.0.1:8765 and opens the window
```

- **Camera**: flash an ESP32-CAM with the standard *CameraWebServer* example and name it `esp32cam`
  (it's found as `http://esp32cam.local`), or set its address in Settings.
- **Run in the background**: copy `systemd/humansense.service` to `~/.config/systemd/user/` and
  `systemctl --user enable --now humansense`.
- **Phone alerts** use KDE Connect. **Power controls** use SteamOS's `steamos-manager`.
- **Android app**: `android/build.sh` (needs the Android SDK build tools; no Gradle).

## How the fall detection works

`camsense.py` reads posture from the shape of each person's box (wide = lying). A **fall** is someone going
from standing to lying within a few seconds while dropping lower in the picture, then staying down. If the
detector loses sight of them, it keeps watching that spot: stillness confirms the fall, movement cancels it.
Lying down slowly, or a toddler plopping down and crawling off, doesn't count. Alerts: desktop notification,
phone ping, alarm sound, and a flashing radar figure.

> **Not a medical or safety device.** It's a fun, helpful extra pair of eyes. It only sees what the camera
> sees, can miss people (for example under a blanket) and can raise false alarms. Don't rely on it alone.

## Files

| | |
|---|---|
| `humansense.py` | the sensor + web server (Wi-Fi sensing, Bluetooth, alerts); standard library only |
| `camsense.py` | ESP32-CAM people detection, posture and fall watch (OpenCV + YOLOX) |
| `index.html` | the app screen · `hud.html` the AR-glasses heads-up display |
| `demo/` | demo server, glasses view, the Short's scene page and the music generator |
| `android/` | the Android app (WebView wrapper with native Wi-Fi/Bluetooth sensing) |

## Sister project
**[🐝 Whobee FPV](https://github.com/balaenriquezofficial/whobee-fpv)**: watch analog and HDZero FPV video on the Legion Go S with a cheap USB Wi-Fi adapter (built on fpvDROID). Human Sense's FPV button opens it.

## Credits & thanks

Made by **Whobeefpv** & **Claude**. Big thanks to the people whose work made this possible:

- **Inspiration:** [SquachWatch-CYD](https://github.com/skizzophrenic/SquachWatch-CYD) by skizzophrenic, for making
  radio-signal watching fun, and [RuView](https://github.com/ruvnet/RuView) by ruvnet, for pushing Wi-Fi people and
  pose sensing in the open. No code was copied from either; they inspired the ideas.
- **Person detector:** [YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) by Megvii via
  [OpenCV Zoo](https://github.com/opencv/opencv_zoo) (Apache-2.0, see `models/LICENSE-yolox`), run with [OpenCV](https://opencv.org).
- **Camera firmware:** Espressif's [Arduino-ESP32](https://github.com/espressif/arduino-esp32) *CameraWebServer* example.
- **Linux & SteamOS pieces:** BlueZ, NetworkManager, KDE Plasma, [KDE Connect](https://kdeconnect.kde.org),
  Valve's steamos-manager and [Waydroid](https://waydro.id).

Full list, licenses, the Dragon Ball fan-tribute note and trademarks: **[CREDITS.md](CREDITS.md)**.
The demo videos' soundtrack is original, synthesized by `demo/make_music.py`. The ad's rap is original, made by Whobeefpv. Code license: MIT (see `LICENSE`).
