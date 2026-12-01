"""What macOS and Windows share: the mic through PortAudio (sounddevice), pasting through pynput, and settings."""
import asyncio, json, os, time

RATE, BLOCK = 16000, 320  # 20 ms of 16-bit mono per read, as the core expects
LOG = lambda m: print(f"{time.strftime('%H:%M:%S')} {m}", flush=True)
NOTIFY = [lambda msg: LOG(f"notice: {msg}")]  # replaced by the tray icon's balloon once the UI is up


def notify(msg: str) -> None:
    NOTIFY[0](msg)


def settings_path(config: str) -> str:
    return os.path.join(config, "settings.json")


def read_setting(config: str, name: str):
    try:
        with open(settings_path(config)) as f:
            return json.load(f).get(name)
    except (OSError, ValueError):
        return None


def save_setting(config: str, key: str, value) -> None:
    path = settings_path(config)
    cfg = {}
    try:
        with open(path) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        pass
    cfg[key] = value
    os.makedirs(config, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(json.dumps(cfg))
    os.replace(tmp, path)


# ---- mic ---------------------------------------------------------------------------------------------------------
def _input_devices():
    """Input devices of the default host API only (Windows lists each mic once per API: MME, DirectSound, WASAPI)."""
    import sounddevice as sd
    try:
        default_api = sd.query_devices(kind="input")["hostapi"]
    except Exception:
        default_api = None
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"] > 0 and (default_api is None or d["hostapi"] == default_api)]


def list_mics() -> list:
    try:
        return [(name, name) for _i, name in _input_devices()]
    except Exception:
        return []


class Mic:
    def __init__(self, mic) -> None:
        import sounddevice as sd
        loop = asyncio.get_running_loop()
        self.q, self.stopped = asyncio.Queue(), False

        def callback(data, _frames, _t, _status):
            loop.call_soon_threadsafe(self.q.put_nowait, bytes(data))

        device = None
        if mic:
            device = next((i for i, name in _input_devices() if name == mic), None)
            if device is None:
                LOG(f"chosen mic {mic!r} not found; using the system default")
        self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, device=device,
                                        callback=callback)
        self.stream.start()

    async def read(self, n: int):
        """The next 20 ms of audio, or None once the mic has stopped."""
        return await self.q.get()

    def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
        self.q.put_nowait(None)


async def open_mic(mic) -> Mic:
    return Mic(mic)


# ---- typing --------------------------------------------------------------------------------------------------------
_kb = []


def keyboard():
    if not _kb:
        from pynput.keyboard import Controller
        _kb.append(Controller())
    return _kb[0]


def press_paste(modifier) -> None:
    kb = keyboard()
    with kb.pressed(modifier):
        kb.press("v")
        kb.release("v")
