"""Settings, stored in config.json. The webhook URL is not in there: see discord_webhook."""
import json
import logging
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).parent
PATH = ROOT / "config.json"

# Lines the old man says BEFORE Goku appears, read from the recording. The macro only
# clicks past a line that is listed here; any other line makes it look for Goku or stop.
SAFE_LINES = [
    "Ahh, there it is. Saiyan Kid's little cell. Bless your heart, kid.",
    "Sit, sit. You've earned a story. Let me tell you about my glory days.",
    "Back in my day, an Animon trainer walked uphill both ways. In the snow. Barefoot.",
    "My rival had a mustache you could lose a whole gym badge in...",
    "...and it just kept going, and going, and going...",
    "...anyway, that was my forty second favorite sandwich. Now, my forty third favorite "
    "sandwich, THAT one was a beauty...",
    "...and THAT is how I saved the champion of the Wa Piece region from losing to the "
    "marines. The end.",
]


@dataclass
class Config:
    confidence: float = 0.85        # lowest confidence accepted for NORMAL or SHINY
    frames: int = 8                 # consecutive frames that must agree
    walk_forward: float = 1.2       # seconds holding W from spawn
    walk_right: float = 1.05        # seconds holding D after that
    afk_enabled: bool = True
    afk_interval: int = 300         # seconds; Roblox disconnects after 20 idle minutes
    afk_x: float = 0.015            # safe click point, as a fraction of the game picture
    afk_y: float = 0.83
    afk_button: str = ""            # "", "left", "right" or "none": see afk_manager
    discord_id: str = ""            # your Discord user ID, for the ping
    safe_lines: list = field(default_factory=lambda: list(SAFE_LINES))
    # Snowflake farming: seconds of walking, measured from the AniCenter spawn mat
    sf_to_nurse: float = 3.0        # W to the nurse; the counter stops you, so more is harmless
    sf_walk_out: float = 3.0        # S out of the door
    sf_to_grass: float = 5.0        # S on, zoomed out, into the grass (5 s in the user's recording)

    def save(self, path=PATH):
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path=PATH):
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cfg = cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})
            cfg.confidence = min(max(float(cfg.confidence), 0.6), 0.99)
            cfg.frames = min(max(int(cfg.frames), 3), 30)
            cfg.afk_interval = min(max(int(cfg.afk_interval), 30), 1080)
            cfg.afk_x, cfg.afk_y = (min(max(float(v), 0.0), 1.0) for v in (cfg.afk_x, cfg.afk_y))
            cfg.discord_id = str(cfg.discord_id or "")
            cfg.sf_to_nurse, cfg.sf_walk_out, cfg.sf_to_grass = (
                min(max(float(v), 0.0), 30.0) for v in (cfg.sf_to_nurse, cfg.sf_walk_out, cfg.sf_to_grass))
            return cfg
        except (ValueError, TypeError, AttributeError) as error:
            logging.getLogger("hunter").error("config.json is damaged, using defaults: %s", error)
            return cls()
