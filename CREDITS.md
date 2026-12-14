# Credits & thanks

Human Sense Super was made by **Whobeefpv**, built together with **Claude** (Anthropic's AI, through Claude Code).
It stands on the shoulders of a lot of generous people. Thank you all.

## Inspiration 💡

- **[SquachWatch-CYD](https://github.com/skizzophrenic/SquachWatch-CYD)** by **skizzophrenic** and its contributors:
  a brilliant, playful take on watching the radio world around you on a Cheap Yellow Display.
  Its spirit of turning wireless signals into something fun to watch inspired this project's defense scan and radar feel.
  *(No code was copied; SquachWatch-CYD is GPL-3.0.)*
- **[RuView](https://github.com/ruvnet/RuView)** by **ruvnet**: ambitious open-source work on sensing people and
  pose from ordinary Wi-Fi signals. It inspired the posture and fall-detection features here, done with a
  camera instead because RuView needs ESP32-S3 CSI hardware. *(No code was copied; RuView is MIT.)*
- The **Wi-Fi sensing research community**, whose papers and projects showed that a router's signal can
  reveal movement in a room.

## Software this project uses or builds on 🛠️

| Project | Used for | License |
|---|---|---|
| [YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) by Megvii | the person-detection model | Apache-2.0 |
| [OpenCV](https://github.com/opencv/opencv) & [OpenCV Zoo](https://github.com/opencv/opencv_zoo) | running the model; the ready-made ONNX file | Apache-2.0 |
| [NumPy](https://numpy.org) | image math for motion and posture | BSD-3-Clause |
| [Arduino-ESP32](https://github.com/espressif/arduino-esp32) by Espressif | the *CameraWebServer* firmware on the ESP32-CAM | LGPL-2.1 |
| [Python](https://www.python.org) | the sensor and web server | PSF |
| [BlueZ](https://www.bluez.org) | Bluetooth scanning on Linux | GPL-2.0 |
| [NetworkManager](https://networkmanager.dev) | Wi-Fi link readings | GPL-2.0 |
| [KDE Connect](https://github.com/KDE/kdeconnect-kde) | fall and presence alerts to your phone | GPL |
| [KDE Plasma](https://kde.org/plasma-desktop/) & SteamOS `steamos-manager` by Valve | the desktop, notifications and power controls | various open-source |
| [Waydroid](https://github.com/waydroid/waydroid) | opening Android camera apps from the CAMS button | GPL-3.0 |
| Android SDK build tools by Google | building the Android app without Gradle | Apache-2.0 |

**Used to make the demo videos and screenshots:** [Google Chrome](https://www.google.com/chrome/) (headless, via the
DevTools protocol), [Deno](https://github.com/denoland/deno) (MIT), [FFmpeg](https://ffmpeg.org) (LGPL/GPL),
the [Noto fonts](https://fonts.google.com/noto) by Google (OFL), and the [GitHub CLI](https://github.com/cli/cli) (MIT)
to publish. The soundtrack is original, synthesized by `demo/make_music.py`.

## Hardware it was built and tested on 🎮

- **Lenovo Legion Go S** (SteamOS), the main device
- **ESP32-CAM**, the ~$10 Wi-Fi camera (ESP32 chip by Espressif)
- **Anbernic RG477V**, for the Android app
- **RayNeo** AR display glasses, for the heads-up display

## Tributes & trademarks

- The optional "dragon" theme is a **fan tribute to *Dragon Ball*** by the late **Akira Toriyama** (Bird Studio /
  Shueisha / Toei Animation). Not affiliated or endorsed. The default look is the original neon theme.
- *Lenovo* and *Legion* are trademarks of Lenovo; *SteamOS* of Valve; *RayNeo* of TCL RayNeo; *Anbernic* of Anbernic;
  *ESP32* of Espressif; *Bluetooth* of the Bluetooth SIG; *Wi-Fi* of the Wi-Fi Alliance; *YouTube* and *Android* of Google.
  They're named only to say what this runs on. This project isn't affiliated with or endorsed by any of them.

If your work helped and you're missing here, please open an issue and we'll add you. 🙏
