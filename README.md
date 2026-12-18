# MobileMediaOut

**Your PC's media output, on your phone's speaker — over WiFi. No Bluetooth.**

A phone paired over Bluetooth only advertises itself as an audio *source*
(it sends to headphones), never as a speaker, so Linux→phone over
Bluetooth doesn't work on stock Android. This skips Bluetooth entirely:
the PC captures its own default output and streams it over the local
WiFi to a web page on the phone, which plays it through the speaker.

```
PC default output ──monitor──▶ ffmpeg ──raw PCM / WiFi──▶ phone browser ──▶ speaker
```

## Run

```bash
# Fedora/Linux (PipeWire or PulseAudio). Windows/macOS: capture differs — see below.
sudo dnf install ffmpeg        # or: sudo apt install ffmpeg
pip install -r requirements.txt
python3 server/main.py
```

The server prints an address and a 6-digit code, e.g.:

```
🌐 On your phone open:  http://192.168.1.50:8000
🔐 Connect code:        123456
```

1. Put the phone on the **same WiFi** as the PC, open that address in Chrome.
2. Enter the 6-digit code, tap **▶ Play PC audio here**.
3. Everything the PC plays (browser, game, system sounds) comes out of
   the phone. The PC's own speakers stay silent only if you mute/route
   them — the stream is a *copy* of the default output (a monitor tap),
   so sound also plays on the PC unless you lower its volume or switch
   its output device. Use the slider on the phone for phone volume.

Stop with the ⏹ button (closes the stream, capture process exits) or
Ctrl+C on the server.

## Notes

- **Latency** ≈ 0.3–0.5 s (240 ms jitter buffer + network). Fine for
  music/video/games; not for rhythm-critical play.
- **Bandwidth** ≈ 1.5 Mbps (48 kHz stereo s16le), LAN only.
- **Ports** 8000 (HTTP) / 8001 (WebSocket), clear of MobileConsole's
  8888/8889 so both can run together. Fedora firewalld blocks them by
  default — open once:
  `sudo firewall-cmd --add-port=8000/tcp --add-port=8001/tcp`
  (add `--permanent` + `sudo firewall-cmd --reload` to survive reboot;
  without this the phone simply cannot reach the server).
- **Security:** 6-digit code, 5 attempts per 5 min, verified IP expires
  after 10 min, binds only the primary private LAN IP. Plain HTTP/WS —
  trusted private network only, never expose to the internet.
- **Different output device?** `MOBILEMEDIA_AUDIO_SOURCE=<sink>.monitor python3 server/main.py`
  (list sinks with `pactl list short sinks`). Falls back to `parecord` if ffmpeg is absent.
- **Browser gotcha:** Chrome may keep playing to the phone speaker even
  with the screen locked only while the tab/AudioContext stays alive;
  keep the page in foreground (or use "Add to Home screen").

## Files

```
server/main.py     HTTP + WebSocket + ffmpeg monitor capture (single file)
client/index.html  code entry + WebAudio player (single file, inline CSS/JS)
```
