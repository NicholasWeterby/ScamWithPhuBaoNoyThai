"""SWYF Thai mod: local voice server (free, runs on the player's NVIDIA graphics card).

The mod sends the same Gemini-style request it sends to the premium server, to http://127.0.0.1:47321/v1/tts,
plus an "X-Voice: <f|m|u>|<voice key>" header. This server clones that caller's sample clip with F5-TTS-THAI
and answers in Gemini's reply format (base64 PCM in candidates[0].content.parts[0].inlineData), so the mod's
existing code plays it.

Started by the mod when the game starts (pythonw, no window). Exits by itself once the game is closed.
Files next to this script: refs/<voice key>.wav + .txt (sample clip and its exact words), refs/index.json
(voice key -> gender, for callers without their own clip), server.log.
"""
import base64, hashlib, json, os, re, socket, subprocess, sys, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REFS = os.path.join(HERE, "refs")
PORT = int(os.environ.get("SWYF_VOICE_PORT", "47321"))
STEPS = int(os.environ.get("SWYF_VOICE_STEPS", "32"))
GAME_EXE = "Scam With Your Friends.exe"
LOG = os.path.join(HERE, "server.log")

# Some home networks stall on IPv6 and drop DNS lookups now and then (seen on the developer's PC): prefer IPv4,
# remember answers, and fall back to Google DNS-over-HTTPS. Only matters for the one-time model download.
_getaddrinfo = socket.getaddrinfo
_dns = {}


def _doh(host):
    import ssl, urllib.request
    with urllib.request.urlopen("https://8.8.8.8/resolve?name=" + host + "&type=A", timeout=10, context=ssl.create_default_context()) as r:
        return [a["data"] for a in json.loads(r.read().decode()).get("Answer", []) if a.get("type") == 1]


def _ipv4_first(host, port=None, *args, **kwargs):
    try:
        res = _getaddrinfo(host, port, *args, **kwargs)
        v4 = [r for r in res if r[0] == socket.AF_INET]
        if v4 and isinstance(host, str): _dns[host] = [r[4][0] for r in v4]
        return v4 or res
    except socket.gaierror:
        if not isinstance(host, str) or host.replace(".", "").isdigit(): raise
        ips = _dns.get(host)
        if not ips:
            try: ips = _doh(host)
            except Exception: ips = None
            if not ips: raise
            _dns[host] = ips
        p = port if isinstance(port, int) else int(port) if str(port).isdigit() else (80 if port == "http" else 443)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, p)) for ip in ips]


socket.getaddrinfo = _ipv4_first

state = {"ready": False, "error": None, "tts": None, "last": time.time(), "lines": 0}
gpu_lock = threading.Lock()


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    try:
        with open(LOG, "a", encoding="utf-8") as f: f.write(line + "\n")
    except OSError: pass


# ---------------------------------------------------------------- Thai text clean-up
DIG = "ศูนย์ หนึ่ง สอง สาม สี่ ห้า หก เจ็ด แปด เก้า".split()
UNITS = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]


def _below_million(n):
    s, out = str(n), []
    for i, ch in enumerate(s):
        d, pos = int(ch), len(s) - i - 1
        if d == 0: continue
        if pos == 1 and d == 1: out.append("สิบ")
        elif pos == 1 and d == 2: out.append("ยี่สิบ")
        elif pos == 0 and d == 1 and len(s) > 1: out.append("เอ็ด")
        else: out.append(DIG[d] + UNITS[pos])
    return "".join(out)


def thai_number(n):
    if n == 0: return "ศูนย์"
    parts, words = [], ""
    while n > 0:
        parts.append(n % 1_000_000); n //= 1_000_000
    for i, p in enumerate(reversed(parts)):
        if p: words += _below_million(p)
        if i < len(parts) - 1: words += "ล้าน"
    return words


def digits(s):
    return " ".join(DIG[int(c)] for c in s if c.isdigit())


def speakable(text):
    """Digits -> Thai words: grouped/long digit runs (cards, phones, codes) one digit at a time, amounts as numbers."""
    def grouped(m): return " " + " ".join(digits(g) for g in re.split(r"[\s-]+", m.group(0))) + " "
    text = re.sub(r"\d{2,}(?:[ -]\d{2,})+", grouped, text)                         # 4512 7809 3316 / 081-234-5678
    def number(m):
        raw = m.group(0)
        if "," in raw: return thai_number(int(raw.replace(",", "")))
        if "." in raw:
            a, b = raw.split(".", 1); return thai_number(int(a)) + "จุด" + digits(b)
        money = re.match(r"\s*(บาท|ดอลลาร์|ล้าน|พัน|หมื่น|แสน)", m.string[m.end():m.end() + 12])
        if not money and (len(raw) >= 7 or raw.startswith("0") and len(raw) > 1):
            return " " + digits(raw) + " "
        return thai_number(int(raw))
    text = re.sub(r"\d{1,3}(?:,\d{3})+|\d+\.\d+|\d+", number, text)
    text = re.sub(r"[*_#~`\"“”<>\[\]{}|]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def phrases(text, first_max=28, rest_max=70):
    """Split a line at Thai phrase breaks (spaces / punctuation) so the first short piece can play while the
    rest is still being made. The first piece is kept short (about one breath); later pieces are longer so
    the voice does not sound chopped."""
    parts = [p for p in re.split(r"(?<=[\s,.!?…])", text) if p.strip()]
    out, cur, limit = [], "", first_max
    for p in parts:
        if cur and len(cur) + len(p) > limit and len(cur.strip()) >= 6:
            out.append(cur.strip()); cur, limit = "", rest_max
        cur += p
    if cur.strip():
        if out and len(cur.strip()) < 6: out[-1] += " " + cur.strip()
        else: out.append(cur.strip())
    return out or [text]


# ---------------------------------------------------------------- sample clips
def load_index():
    try:
        with open(os.path.join(REFS, "index.json"), encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError): return {}


INDEX = load_index()


def ref_for(gender, key):
    """(wav, text) for this caller: its own clip, else a stable pick among clips of the same gender."""
    key = re.sub(r"[^A-Za-z0-9_\-/]", "", key or "")[:120]
    for k in (key, key.split("/")[-1]):
        wav = os.path.join(REFS, k + ".wav")
        if k and os.path.isfile(wav) and os.path.isfile(wav[:-4] + ".txt"):
            return wav, open(wav[:-4] + ".txt", encoding="utf-8").read().strip()
    pool = sorted(k for k, g in INDEX.items() if g == gender and os.path.isfile(os.path.join(REFS, k + ".wav")))
    if not pool: pool = sorted(f[:-4] for f in os.listdir(REFS) if f.endswith(".wav"))
    k = pool[int(hashlib.md5(key.encode()).hexdigest(), 16) % len(pool)]
    wav = os.path.join(REFS, k + ".wav")
    return wav, open(wav[:-4] + ".txt", encoding="utf-8").read().strip()


# ---------------------------------------------------------------- model
def load_model():
    try:
        t = time.time()
        import torch
        from f5_tts_th import utils_infer
        from f5_tts_th.tts import TTS
        # the reference clip is cut and resampled on every line otherwise
        orig, cache = utils_infer.preprocess_ref_audio_text, {}
        def cached(ref_audio, ref_text, *a, **k):
            key = (ref_audio, ref_text)
            if key not in cache: cache[key] = orig(ref_audio, ref_text, *a, show_info=lambda *_: None)
            return cache[key]
        utils_infer.preprocess_ref_audio_text = cached
        import f5_tts_th.tts as tts_mod
        tts_mod.preprocess_ref_audio_text = cached
        tts = TTS(model="v1")
        wav, txt = ref_for("f", "")
        tts.infer(ref_audio=wav, ref_text=txt, gen_text="สวัสดีค่ะ", step=8)   # warm-up: first CUDA run is slow
        state["tts"], state["ready"] = tts, True
        log(f"ready in {time.time() - t:.1f} s on {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'}, steps {STEPS}")
    except Exception:
        state["error"] = traceback.format_exc()[-800:]
        log("model failed:\n" + state["error"])


def synth(text, gender, key):
    wav, ref_text = ref_for(gender, key)
    with gpu_lock:
        t = time.time()
        audio = state["tts"].infer(ref_audio=wav, ref_text=ref_text, gen_text=text, step=STEPS, speed=1.0)
        took = time.time() - t
    import numpy as np
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    state["lines"] += 1
    log(f"{key or '?'} -> {os.path.basename(wav)}: {len(text)} chars, {len(pcm) / 48000:.1f} s audio in {took:.2f} s")
    return pcm


def reply(pcm):
    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000",
                                                                  "data": base64.b64encode(pcm).decode()}}]}}]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def send(self, code, obj, ctype="application/json"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        state["last"] = time.time()
        if self.path.startswith("/v1/ping"):
            return self.send(200, {"ok": True, "ready": state["ready"], "error": bool(state["error"]), "steps": STEPS, "lines": state["lines"]})
        self.send(404, {"error": "not_found"})

    def do_POST(self):
        state["last"] = time.time()
        if not self.path.startswith("/v1/tts"):
            return self.send(404, {"error": "not_found"})
        body = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
        if not state["ready"]:
            return self.send(503, {"error": "loading" if not state["error"] else "broken", "message": "เสียงโลคอลกำลังโหลด"})
        try:
            j = json.loads(body)
            text = speakable(j["contents"][0]["parts"][0]["text"])[:400]
            gender, _, key = (self.headers.get("X-Voice", "u|") + "|").partition("|")
            key = key.rstrip("|")
            if not text: return self.send(400, {"error": "empty"})
        except Exception:
            log("tts failed:\n" + traceback.format_exc()[-600:])
            return self.send(500, {"error": "tts_failed"})
        if "stream=0" in self.path:
            return self.send(200, reply(synth(text, gender, key)))
        # stream: one event per phrase, sent as soon as that phrase is made (no Content-Length, connection closes at the end)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            for piece in phrases(text):
                pcm = synth(piece, gender, key)
                self.wfile.write(("data: " + json.dumps(reply(pcm)) + "\r\n\r\n").encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            log("player hung up mid-line")
        except Exception:
            log("tts failed mid-line:\n" + traceback.format_exc()[-600:])


# ---------------------------------------------------------------- lifetime
def game_running():
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}", "/NH"], capture_output=True, text=True,
                             timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return GAME_EXE.lower() in out.lower()
    except Exception:
        return True


def follow_game(pid):
    # Started by the mod with the game's process id: quit the moment the game does, so Steam stops showing
    # the game as running (Steam counts this server as part of the game).
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = k.OpenProcess(0x00100000, False, pid)            # SYNCHRONIZE
        if not h:
            log("game process %d not found: exiting" % pid); os._exit(0)
        k.WaitForSingleObject(h, 0xFFFFFFFF)
        log("game closed: exiting"); os._exit(0)
    except Exception as e:
        log("cannot follow game process: %s" % e)


def watchdog():
    started, misses = time.time(), 0
    while True:
        time.sleep(30)
        if time.time() - started < 180: continue          # the game may still be starting
        misses = 0 if game_running() else misses + 1
        if misses >= 2 and time.time() - state["last"] > 60:
            log("game closed: exiting"); os._exit(0)


def main():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", PORT)); s.close()
    except OSError:
        log("already running on port %d" % PORT); return
    try:
        if os.path.getsize(LOG) > 2_000_000: os.remove(LOG)
    except OSError: pass
    log(f"starting (python {sys.version.split()[0]}, refs {len([f for f in os.listdir(REFS) if f.endswith('.wav')])})")
    threading.Thread(target=load_model, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    if "--game-pid" in sys.argv:
        pid = int(sys.argv[sys.argv.index("--game-pid") + 1])
        threading.Thread(target=follow_game, args=(pid,), daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    if "--say" in sys.argv:                                  # quick test: --say <voice key> <text>
        load_model(); i = sys.argv.index("--say")
        pcm = synth(speakable(sys.argv[i + 2]), "u", sys.argv[i + 1])
        print(len(pcm) / 48000, "s"); sys.exit(0)
    if "--text" in sys.argv:
        print(speakable(sys.argv[sys.argv.index("--text") + 1])); sys.exit(0)
    main()
