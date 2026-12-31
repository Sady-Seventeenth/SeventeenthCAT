"""Persistent wave presets and real Yandex radio batches."""

import logging

from core.config import load_config, update_config

logger = logging.getLogger(__name__)

MOODS = [("Любое настроение", "all"), ("Радостное", "fun"), ("Бодрое", "active"),
         ("Спокойное", "calm"), ("Грустное", "sad")]
DIVERSITIES = [("Мой вкус", "default"), ("Знакомая музыка", "favorite"),
               ("Больше открытий", "discover"), ("Популярное", "popular")]
LANGUAGES = [("Любой язык", "any"), ("На русском", "russian"), ("На других языках", "not-russian")]
DEFAULT_PRESET = {"mood": "all", "diversity": "default", "language": "any", "seed_likes": True, "source_balance": 50}
BUILTIN_PRESETS = [
    {"name": "Моя волна", **DEFAULT_PRESET},
    {"name": "Тихий вечер", **DEFAULT_PRESET, "mood": "calm", "diversity": "favorite"},
    {"name": "Заряд энергии", **DEFAULT_PRESET, "mood": "active"},
    {"name": "Новые открытия", **DEFAULT_PRESET, "diversity": "discover"},
]


def normalize_preset(preset=None):
    if not isinstance(preset, dict):
        preset = {}
    result = {**DEFAULT_PRESET, **(preset or {})}
    for key, options in (("mood", MOODS), ("diversity", DIVERSITIES), ("language", LANGUAGES)):
        if result[key] not in [value for _, value in options]:
            result[key] = DEFAULT_PRESET[key]
    result["seed_likes"] = bool(result["seed_likes"])
    try:
        sb = int(result.get("source_balance", 50))
        result["source_balance"] = max(0, min(100, sb))
    except (TypeError, ValueError):
        result["source_balance"] = 50
    return result


def active_preset():
    return normalize_preset(load_config().get("wave_preset"))


def save_active_preset(preset):
    update_config(wave_preset=normalize_preset(preset))


def get_presets():
    custom = load_config().get("wave_presets", [])
    if not isinstance(custom, list):
        custom = []
    return [dict(p) for p in BUILTIN_PRESETS] + [normalize_preset(p) for p in custom if isinstance(p, dict) and p.get("name")]


def save_preset(name, preset):
    name = name.strip()[:80]
    if not name:
        raise ValueError("Введите название пресета.")
    if name.casefold() in {p["name"].casefold() for p in BUILTIN_PRESETS}:
        raise ValueError("Это имя встроенного пресета. Выбери своё название.")
    custom = load_config().get("wave_presets", [])
    if not isinstance(custom, list):
        custom = []
    custom = [p for p in custom if isinstance(p, dict) and p.get("name", "").casefold() != name.casefold()]
    custom.append({**normalize_preset(preset), "name": name[:80]})
    update_config(wave_presets=custom)


def delete_preset(name):
    custom = load_config().get("wave_presets", [])
    if not isinstance(custom, list):
        custom = []
    update_config(wave_presets=[p for p in custom if isinstance(p, dict) and p.get("name") != name])


def fetch_wave_batch(backend, preset, session=None, exclude_ids=None, fallback_backend=None):
    """Called only in a background worker; never on Qt's event thread."""
    preset = normalize_preset(preset)
    from .recommendation_engine import HybridRecommendationEngine
    created_fb = False
    if fallback_backend is None:
        try:
            from .fallback_backend import FallbackBackend
            fallback_backend = FallbackBackend()
            created_fb = True
        except Exception:
            fallback_backend = None

    is_initial = (session is None)
    engine = HybridRecommendationEngine(backend, fallback_backend)
    batch_limit = 5 if is_initial else 15
    try:
        tracks, new_session = engine.fetch_batch(preset, session, exclude_ids, limit=batch_limit)
    finally:
        if created_fb and fallback_backend is not None and hasattr(fallback_backend, "shutdown"):
            try:
                fallback_backend.shutdown()
            except Exception:
                pass
    if not tracks and is_initial:
        raise ValueError("Не удалось подобрать треки для этой волны. Проверьте интернет или смените пресет.")
    return tracks, new_session
