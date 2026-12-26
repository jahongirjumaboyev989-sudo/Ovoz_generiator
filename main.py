"""Ovoz Studio — o'zbekcha matnni ovozga aylantiruvchi ilova (telefon va kompyuter)."""

from __future__ import annotations

import asyncio
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import edge_tts
import flet as ft

try:
    import flet_audio as fa
except ImportError:
    fa = None  # Kompyuterda flet-audio o'rnatilmagan bo'lsa pygame zaxira sifatida ishlatiladi.

try:
    import pygame
except ImportError:
    pygame = None

try:
    import soundfile as sf
except ImportError:
    sf = None


APP_DIR = Path(__file__).resolve().parent
ASSETS_DIR = APP_DIR / "assets"
# Telefonga o'rnatilganda Flet yozish mumkin bo'lgan papkani shu o'zgaruvchida beradi.
SAVE_DIR = Path(os.getenv("FLET_APP_STORAGE_DATA") or APP_DIR) / "ovozlar"

GOLD_ACCENT = "#D4AF37"
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Yangi shablon qo'shish uchun shu lug'atga yozing.
SHABLONLAR: dict[str, str] = {
    "salom": "Assalomu alaykum! Ishlaringiz yaxshimi? Bugungi kuningiz unumli va xayrli o'tsin!",
    "rahmat": "Katta rahmat! Yordamingiz va e'tiboringiz uchun minnatdorman.",
    "tabrik": "Bayramingiz muborak bo'lsin! Sizga sog'lik, baxt va ulkan zafarlar tilayman!",
    "eslatma": "Eslatma: rejalashtirilgan ishlaringizni o'z vaqtida ko'rib chiqishni unutmang.",
}
IKONKALAR = {
    "salom": ft.Icons.WAVING_HAND_ROUNDED,
    "rahmat": ft.Icons.FAVORITE_ROUNDED,
    "tabrik": ft.Icons.CELEBRATION_ROUNDED,
    "eslatma": ft.Icons.ALARM_ROUNDED,
}


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    subtitle: str
    icon: ft.IconData
    colors: tuple[str, str]


VOICES = (
    Voice("uz-UZ-SardorNeural", "Sardor", "Erkak ovozi", ft.Icons.FACE_ROUNDED, ("#6366F1", "#8B5CF6")),
    Voice("uz-UZ-MadinaNeural", "Madina", "Ayol ovozi", ft.Icons.FACE_3_ROUNDED, ("#DB2777", "#9333EA")),
)

DEFAULT_PITCH = -3
DEFAULT_RATE = -17
DEFAULT_NAME = "natija"
HISTORY_LIMIT = 10
WAVE = (10, 18, 26, 14, 30, 22, 32, 16, 24, 12, 28, 18, 22, 10, 26, 16, 20, 12)


@dataclass
class Track:
    name: str
    path: Path
    size_bytes: int
    voice: Voice | None = None
    data: bytes | None = None

    def read_bytes(self) -> bytes:
        if self.data is not None:
            return self.data
        if not self.path.exists():
            raise FileNotFoundError(f"Audio fayl topilmadi: {self.name}")
        content = self.path.read_bytes()
        self.data = content
        self.size_bytes = len(content)
        return content

    @property
    def accent(self) -> str:
        return self.voice.colors[0] if self.voice else GOLD_ACCENT

    @property
    def label(self) -> str:
        size_kb = max(1, round(self.size_bytes / 1024)) if self.size_bytes else 0
        source = self.voice.name if self.voice else "Saqlangan audio"
        return f"{source} • {size_kb} KB" if size_kb else source


# ----------------------------------------------------------------------------
#  Emblema, matn, fayl nomi va ovoz yaratish
# ----------------------------------------------------------------------------
def find_emblem_src() -> str | None:
    """Avval assets/icon.png ni, bo'lmasa main.py yonidagi rasmni topadi."""
    for name in ("icon.png", "emblem.png", "emblem.jpg", "emblem.jpeg"):
        candidate = ASSETS_DIR / name
        if candidate.is_file():
            return name
    for entry in sorted(APP_DIR.iterdir()):
        if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
            return str(entry)
    return None


def resolve_text(raw: str) -> str:
    """"salom" kabi buyruq yozilsa shablonni, aks holda matnning o'zini qaytaradi."""
    text = raw.strip()
    return SHABLONLAR.get(text.lower(), text)


def safe_stem(raw: str) -> str:
    """Taqiqlangan belgilar, papka yo'llari va Windows zahira nomlarini tozalaydi."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw.strip())
    name = re.sub(r"\.mp3$", "", name, flags=re.IGNORECASE).strip(" .")
    stem = name[:80] or DEFAULT_NAME
    if stem.upper() in WINDOWS_RESERVED:
        stem = f"_{stem}"
    return stem


def safe_filename(raw: str) -> str:
    return f"{safe_stem(raw)}.mp3"


def fmt_time(ms: int) -> str:
    seconds = max(0, ms) // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def cleanup_stale_parts() -> None:
    """Oldingi uzilib qolgan urinishlardan qolgan .part fayllarini tozalaydi."""
    if not SAVE_DIR.exists():
        return
    for part in SAVE_DIR.glob("*.part"):
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def load_existing_history(limit: int = HISTORY_LIMIT) -> list[Track]:
    """ovozlar/ papkasidagi eski MP3 fayllarni yangidan eskiga qarab yuklaydi."""
    if not SAVE_DIR.exists():
        return []
    files: list[tuple[float, Path]] = []
    for entry in SAVE_DIR.glob("*.mp3"):
        try:
            stat = entry.stat()
            if entry.is_file() and stat.st_size > 0:
                files.append((stat.st_mtime, entry))
        except OSError:
            continue
    files.sort(key=lambda item: item[0], reverse=True)
    tracks: list[Track] = []
    for _, path in files[:limit]:
        try:
            tracks.append(Track(name=path.name, path=path, size_bytes=path.stat().st_size))
        except OSError:
            continue
    return tracks


def save_unique_mp3(data: bytes, raw_name: str, directory: Path = SAVE_DIR) -> Path:
    """Oldingi faylga tegmasdan, atomik tarzda yangi noyob MP3 fayl yaratadi."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = safe_stem(raw_name)
    counter = 1
    while True:
        filename = f"{stem}.mp3" if counter == 1 else f"{stem}_{counter}.mp3"
        target = directory / filename
        try:
            with open(target, "xb") as dst:
                dst.write(data)
            return target
        except FileExistsError:
            counter += 1
        except Exception:
            target.unlink(missing_ok=True)
            raise


async def synthesize(text: str, voice: str, pitch: int, rate: int, raw_name: str) -> tuple[Path, bytes]:
    """Har safar yangi noyob MP3 yaratadi; xatolik bo'lsa eski fayllarga tegmaydi."""
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(suffix=".part", dir=SAVE_DIR)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        communicate = edge_tts.Communicate(text, voice, pitch=f"{pitch:+d}Hz", rate=f"{rate:+d}%")
        await asyncio.wait_for(communicate.save(str(tmp)), timeout=60 + len(text) / 20)
        data = tmp.read_bytes()
        if not data:
            raise RuntimeError("Bo'sh audio qaytdi.")
        target = save_unique_mp3(data, raw_name, SAVE_DIR)
        return target, data
    finally:
        tmp.unlink(missing_ok=True)


# ----------------------------------------------------------------------------
#  Kompyuter uchun zaxira audio pleyer (flet-audio o'rnatilmaganda)
# ----------------------------------------------------------------------------
def _read_duration_ms(path: Path) -> int:
    if sf is not None:
        try:
            return max(0, int(round(float(sf.info(str(path)).duration) * 1000)))
        except Exception:
            pass
    if pygame is not None:
        try:
            return max(0, int(round(float(pygame.mixer.Sound(str(path)).get_length()) * 1000)))
        except Exception:
            pass
    return 0


class LocalAudioPlayer:
    """pygame + soundfile orqali ilova ichida MP3 ijro etuvchi zaxira pleyer."""

    def __init__(self) -> None:
        self._ready = False
        self.path: Path | None = None
        self.duration_ms: int = 0
        self.status: str = "stopped"  # stopped | playing | paused
        self._offset_ms: int = 0

    def _ensure_init(self) -> None:
        if pygame is None:
            raise RuntimeError("Audio ijro etish uchun `flet-audio` yoki `pygame` o'rnating.")
        if not self._ready:
            pygame.mixer.init()
            self._ready = True

    def load(self, path: Path) -> int:
        self.release()
        self.path = path
        self.duration_ms = _read_duration_ms(path)
        self._offset_ms = 0
        self.status = "stopped"
        return self.duration_ms

    def play(self, start_ms: int | None = None) -> None:
        if not self.path or not self.path.exists():
            raise FileNotFoundError("Ijro etish uchun audio fayl topilmadi.")
        self._ensure_init()
        pos_ms = self._offset_ms if start_ms is None else start_ms
        if self.duration_ms > 0:
            pos_ms = max(0, min(self.duration_ms, pos_ms))
        else:
            pos_ms = max(0, pos_ms)

        pygame.mixer.music.load(str(self.path))
        try:
            pygame.mixer.music.play(start=pos_ms / 1000.0)
        except Exception:
            pos_ms = 0
            pygame.mixer.music.play()
        self._offset_ms = pos_ms
        self.status = "playing"

    def pause(self) -> None:
        if self.status != "playing":
            return
        self._offset_ms = self.current_ms()
        pygame.mixer.music.pause()
        self.status = "paused"

    def resume(self) -> None:
        if self.status != "paused":
            self.play(self._offset_ms)
            return
        pygame.mixer.music.unpause()
        self.status = "playing"

    def stop(self) -> None:
        if self._ready:
            pygame.mixer.music.stop()
        self._offset_ms = 0
        self.status = "stopped"

    def seek(self, ms: int) -> None:
        target = max(0, min(self.duration_ms, ms)) if self.duration_ms > 0 else max(0, ms)
        if self.status == "playing":
            self.play(target)
        else:
            self._offset_ms = target

    def current_ms(self) -> int:
        if self.status != "playing" or not self._ready:
            return self._offset_ms
        elapsed = pygame.mixer.music.get_pos()
        if elapsed < 0:
            return self._offset_ms
        pos = self._offset_ms + int(elapsed)
        return min(self.duration_ms, pos) if self.duration_ms > 0 else pos

    def is_busy(self) -> bool:
        return self._ready and bool(pygame.mixer.music.get_busy())

    def release(self) -> None:
        if self._ready:
            try:
                pygame.mixer.music.stop()
                if hasattr(pygame.mixer.music, "unload"):
                    pygame.mixer.music.unload()
            except Exception:
                pass
        self._offset_ms = 0
        self.status = "stopped"


# ----------------------------------------------------------------------------
#  Interfeys
# ----------------------------------------------------------------------------
def main(page: ft.Page) -> None:
    cleanup_stale_parts()

    page.title = "Ovoz Studio"
    page.padding = 0
    page.bgcolor = ft.Colors.SURFACE
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = ft.Theme(
        color_scheme_seed="#6366F1",
        color_scheme=ft.ColorScheme(
            primary="#4F46E5",
            surface="#F3F4FF",
            surface_container_low="#FFFFFF",
            surface_container_high="#E9EAFB",
            outline_variant="#DEE0F5",
        ),
    )
    page.dark_theme = ft.Theme(
        color_scheme_seed="#6366F1",
        color_scheme=ft.ColorScheme(
            primary="#A5B4FC",
            surface="#0B0E1D",
            surface_container_low="#141830",
            surface_container_high="#1E2343",
            outline_variant="#282E55",
        ),
    )

    is_mobile = bool(page.platform and page.platform.is_mobile())
    if not page.web and not is_mobile:
        page.window.width = 520
        page.window.height = 840
        page.window.min_width = 390
        page.window.min_height = 640

    use_flet_audio = fa is not None
    voice = VOICES[0]
    track: Track | None = None
    history: list[Track] = load_existing_history()
    play_state = "stopped"  # stopped | playing | paused
    position = 0
    duration = 0
    seeking = False
    busy = False
    wave_token = 0

    file_picker = ft.FilePicker()
    share = ft.Share()
    audio = fa.Audio(release_mode=fa.ReleaseMode.STOP) if use_flet_audio else None
    local_player = None if use_flet_audio else LocalAudioPlayer()

    def toast(message: str, error: bool = False) -> None:
        page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=ft.Colors.WHITE),
                bgcolor="#DC2626" if error else "#059669",
                behavior=ft.SnackBarBehavior.FLOATING,
                margin=ft.Margin.only(left=12, right=12, bottom=92),
                duration=2600,
            )
        )

    def card(*controls: ft.Control) -> ft.Container:
        return ft.Container(
            padding=16,
            border_radius=24,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(
                list(controls),
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

    def heading(title: str, trailing: ft.Control | None = None) -> ft.Row:
        controls: list[ft.Control] = [ft.Text(title, size=15, weight=ft.FontWeight.W_700, expand=True)]
        if trailing:
            controls.append(trailing)
        return ft.Row(controls, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def gradient(colors: tuple[str, str]) -> ft.LinearGradient:
        return ft.LinearGradient(
            begin=ft.Alignment.TOP_LEFT,
            end=ft.Alignment.BOTTOM_RIGHT,
            colors=list(colors),
        )

    # ---------------- Matn ----------------
    counter = ft.Text("0 belgi • 0 so'z", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

    def update_counter() -> None:
        value = text_field.value or ""
        counter.value = f"{len(value)} belgi • {len(value.split())} so'z"

    def on_text_change() -> None:
        update_counter()
        counter.update()

    text_field = ft.TextField(
        hint_text="Matnni shu yerga yozing...",
        multiline=True,
        min_lines=5,
        max_lines=9,
        text_size=16,  # 16 dan kichik bo'lsa telefon brauzeri ekranni kattalashtiradi
        border=ft.NoInputBorder(),
        content_padding=0,
        on_change=on_text_change,
    )

    def use_template(key: str) -> None:
        text_field.value = SHABLONLAR[key]
        update_counter()
        page.update()

    def clear_text() -> None:
        text_field.value = ""
        update_counter()
        page.update()

    chips = ft.Row(
        scroll=ft.ScrollMode.HIDDEN,
        spacing=8,
        controls=[
            ft.Chip(
                label=k.capitalize(),
                leading=ft.Icon(IKONKALAR.get(k, ft.Icons.CHAT_ROUNDED), size=16, color=ft.Colors.PRIMARY),
                on_click=lambda _, k=k: use_template(k),
            )
            for k in SHABLONLAR
        ],
    )

    # ---------------- Ovoz ----------------
    voice_row = ft.Row(spacing=12)

    def render_voices() -> None:
        voice_row.controls = []
        for v in VOICES:
            active = v == voice
            fg = ft.Colors.WHITE if active else ft.Colors.ON_SURFACE
            voice_row.controls.append(
                ft.Container(
                    expand=True,
                    padding=14,
                    border_radius=20,
                    ink=True,
                    gradient=gradient(v.colors) if active else None,
                    bgcolor=None if active else ft.Colors.SURFACE_CONTAINER_HIGH,
                    on_click=lambda _, v=v: select_voice(v),
                    content=ft.Column(
                        spacing=2,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Icon(v.icon, size=34, color=fg),
                            ft.Text(v.name, size=16, weight=ft.FontWeight.W_700, color=fg),
                            ft.Text(v.subtitle, size=12, color=fg),
                        ],
                    ),
                )
            )

    def select_voice(v: Voice, refresh: bool = True) -> None:
        nonlocal voice
        voice = v
        render_voices()
        generate_btn.gradient = gradient(v.colors)
        if refresh:
            page.update()

    # ---------------- Sozlamalar ----------------
    rate_value = ft.Text(f"{DEFAULT_RATE:+d}%", weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY)
    pitch_value = ft.Text(f"{DEFAULT_PITCH:+d} Hz", weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY)

    def on_slider(_e: ft.ControlEvent | None = None, refresh: bool = True) -> None:
        rate_value.value = f"{int(rate_slider.value):+d}%"
        pitch_value.value = f"{int(pitch_slider.value):+d} Hz"
        if refresh:
            page.update()

    rate_slider = ft.Slider(min=-50, max=50, divisions=100, value=DEFAULT_RATE, on_change=on_slider)
    pitch_slider = ft.Slider(min=-30, max=30, divisions=60, value=DEFAULT_PITCH, on_change=on_slider)

    def reset_sliders(_e: ft.ControlEvent | None = None, refresh: bool = True) -> None:
        rate_slider.value = DEFAULT_RATE
        pitch_slider.value = DEFAULT_PITCH
        on_slider(refresh=refresh)

    name_field = ft.TextField(
        label="Fayl nomi (har safar yangi raqamlanadi)",
        value=DEFAULT_NAME,
        suffix=ft.Text(".mp3"),
        text_size=16,
        border=ft.OutlineInputBorder(border_radius=ft.BorderRadius.all(14)),
    )

    # ---------------- Pleyer ----------------
    track_title = ft.Text(size=14, weight=ft.FontWeight.W_700, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    track_sub = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
    time_now = ft.Text("00:00", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
    time_total = ft.Text("00:00", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
    play_btn = ft.IconButton(
        ft.Icons.PLAY_ARROW_ROUNDED,
        icon_size=28,
        icon_color=ft.Colors.WHITE,
        bgcolor=ft.Colors.INDIGO,
    )
    wave_bars = [
        ft.Container(
            width=4,
            height=h,
            border_radius=9,
            bgcolor=ft.Colors.PRIMARY,
            animate=ft.Animation(160, ft.AnimationCurve.EASE_OUT),
        )
        for h in WAVE
    ]

    def sync_player() -> None:
        play_btn.icon = ft.Icons.PAUSE_ROUNDED if play_state == "playing" else ft.Icons.PLAY_ARROW_ROUNDED
        seek_slider.max = max(1, duration)
        seek_slider.disabled = duration <= 0
        if not seeking:
            seek_slider.value = max(0, min(position, seek_slider.max))
            time_now.value = fmt_time(position)
        time_total.value = fmt_time(duration)

    async def animate_wave(token: int) -> None:
        nonlocal position
        step = 0
        while token == wave_token and play_state == "playing":
            if local_player is not None:
                if not local_player.is_busy():
                    local_player.stop()
                    position = 0
                    set_play_state("stopped")
                    sync_player()
                    page.update()
                    break
                position = local_player.current_ms()
                sync_player()

            for i, (bar, base) in enumerate(zip(wave_bars, WAVE)):
                bar.height = max(6, int(base * (0.45 + 0.7 * abs(math.sin(step * 0.6 + i * 0.7)))))
            step += 1
            page.update()
            await asyncio.sleep(0.16)

    def set_play_state(new: str) -> None:
        nonlocal play_state, wave_token
        if new == play_state:
            return
        play_state = new
        wave_token += 1
        if new == "playing":
            page.run_task(animate_wave, wave_token)
        else:
            for bar, base in zip(wave_bars, WAVE):
                bar.height = base

    if use_flet_audio and audio is not None:
        def on_audio_state(e: fa.AudioStateChangeEvent) -> None:
            nonlocal position
            if e.state == fa.AudioState.PLAYING:
                set_play_state("playing")
            elif e.state == fa.AudioState.PAUSED:
                set_play_state("paused")
            else:
                set_play_state("stopped")
                position = 0
            sync_player()
            page.update()

        def on_position(e: fa.AudioPositionChangeEvent) -> None:
            nonlocal position
            if play_state == "playing":
                position = e.position
                sync_player()
                page.update()

        def on_duration(e: fa.AudioDurationChangeEvent) -> None:
            nonlocal duration
            duration = e.duration.in_milliseconds
            sync_player()
            page.update()

        audio.on_state_change = on_audio_state
        audio.on_position_change = on_position
        audio.on_duration_change = on_duration

    async def toggle_play() -> None:
        if not track:
            return
        try:
            if use_flet_audio and audio is not None:
                if play_state == "playing":
                    await audio.pause()
                elif play_state == "paused":
                    await audio.resume()
                else:
                    await audio.play(position)
            elif local_player is not None:
                if play_state == "playing":
                    local_player.pause()
                    position_now = local_player.current_ms()
                    _set_local_state("paused", position_now)
                elif play_state == "paused":
                    local_player.resume()
                    _set_local_state("playing", local_player.current_ms())
                else:
                    if local_player.path != track.path:
                        local_player.load(track.path)
                    local_player.play(position)
                    _set_local_state("playing", position)
        except Exception as exc:
            toast(f"Ijro etib bo'lmadi: {exc}", error=True)

    def _set_local_state(new_state: str, pos_ms: int) -> None:
        nonlocal position
        position = pos_ms
        set_play_state(new_state)
        sync_player()
        page.update()

    async def stop_audio() -> None:
        nonlocal position
        position = 0
        set_play_state("stopped")
        sync_player()
        page.update()
        if use_flet_audio and audio is not None and track:
            try:
                await audio.pause()
                await audio.seek(0)
            except Exception:
                pass
        elif local_player is not None:
            local_player.stop()

    def on_seek_start() -> None:
        nonlocal seeking
        seeking = True

    def on_seek_change() -> None:
        time_now.value = fmt_time(int(seek_slider.value))
        time_now.update()

    async def on_seek_end() -> None:
        nonlocal seeking, position
        seeking = False
        position = int(seek_slider.value)
        try:
            if use_flet_audio and audio is not None:
                if play_state != "stopped":
                    await audio.seek(position)
            elif local_player is not None:
                local_player.seek(position)
        except Exception as exc:
            toast(f"O'tkazib bo'lmadi: {exc}", error=True)
        sync_player()
        page.update()

    seek_slider = ft.Slider(
        min=0,
        max=1,
        value=0,
        disabled=True,
        expand=True,
        on_change_start=on_seek_start,
        on_change=on_seek_change,
        on_change_end=on_seek_end,
    )

    def show_player() -> None:
        # Klaviatura ochiqligida pleyer yashiriladi, aks holda matn maydoniga joy qolmaydi.
        bottom_inset = page.media.view_insets.bottom if page.media and page.media.view_insets else 0
        player_box.visible = track is not None and bottom_inset == 0

    def on_media_change() -> None:
        show_player()
        page.update()

    async def autoplay() -> None:
        try:
            if use_flet_audio and audio is not None:
                await audio.play()
            elif local_player is not None and track is not None:
                local_player.play(0)
                _set_local_state("playing", 0)
        except Exception:
            pass  # brauzer avtomatik ijroni bloklasa, foydalanuvchi Play tugmasini bosadi

    async def load_track(new: Track, auto_start: bool = True) -> None:
        """Trekni pleyerga yuklaydi va xohlasa ijro etishni boshlaydi."""
        nonlocal track, position, duration
        if not new.path.exists():
            toast(f"Fayl topilmadi: {new.name}", error=True)
            return

        if use_flet_audio and audio is not None:
            if play_state == "playing":
                try:
                    await audio.pause()
                except Exception:
                    pass
            set_play_state("stopped")
            same_track = track is not None and track.path == new.path
            try:
                audio_bytes = new.read_bytes()
            except Exception as exc:
                toast(f"Faylni o'qib bo'lmadi: {exc}", error=True)
                return
            if not same_track:
                duration = 0
                audio.src = audio_bytes
        elif local_player is not None:
            set_play_state("stopped")
            duration = local_player.load(new.path)

        track, position = new, 0
        track_title.value = new.name
        track_sub.value = new.label
        accent = new.accent
        play_btn.bgcolor = accent
        for bar in wave_bars:
            bar.bgcolor = accent
        show_player()
        sync_player()
        page.update()
        if auto_start:
            page.run_task(autoplay)

    async def save_track() -> None:
        if not track:
            return
        try:
            content = track.read_bytes()
            path = await file_picker.save_file(file_name=track.name, src_bytes=content)
            if path:
                toast("Fayl saqlandi")
        except Exception as exc:
            toast(f"Saqlab bo'lmadi: {exc}", error=True)

    async def share_track() -> None:
        if not track:
            return
        try:
            content = track.read_bytes()
            await share.share_files(
                [ft.ShareFile.from_bytes(content, mime_type="audio/mpeg", name=track.name)]
            )
        except Exception:
            toast("Bu qurilmada ulashib bo'lmadi. «Saqlash» tugmasidan foydalaning.", error=True)

    def open_save_folder() -> None:
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(SAVE_DIR))
            else:
                subprocess.Popen(["xdg-open", str(SAVE_DIR)])
        except Exception as exc:
            toast(f"Papkani ochib bo'lmadi: {exc}", error=True)

    def cleanup_audio() -> None:
        nonlocal wave_token
        wave_token += 1
        if local_player is not None:
            local_player.release()

    play_btn.on_click = toggle_play

    player_box = ft.Container(
        visible=False,
        padding=12,
        border_radius=22,
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        content=ft.Column(
            spacing=2,
            controls=[
                ft.Row(
                    controls=[
                        play_btn,
                        ft.Column([track_title, track_sub], spacing=0, expand=True),
                        ft.IconButton(ft.Icons.STOP_ROUNDED, tooltip="To'xtatish", on_click=stop_audio),
                        ft.IconButton(ft.Icons.DOWNLOAD_ROUNDED, tooltip="Saqlash", on_click=save_track),
                        ft.IconButton(ft.Icons.SHARE_ROUNDED, tooltip="Ulashish", on_click=share_track),
                    ],
                    spacing=4,
                ),
                ft.Row(wave_bars, height=36, alignment=ft.MainAxisAlignment.CENTER, spacing=4),
                ft.Row([time_now, seek_slider, time_total], spacing=0),
            ],
        ),
    )

    # ---------------- Tarix ----------------
    folder_btn = ft.IconButton(
        ft.Icons.FOLDER_OPEN_ROUNDED,
        tooltip="ovozlar papkasini ochish",
        visible=not page.web and not is_mobile,
        on_click=open_save_folder,
    )
    history_column = ft.Column(spacing=4)
    history_card = card(heading("So'nggi ovozlar", folder_btn), history_column)

    def render_history() -> None:
        history_card.visible = bool(history)
        history_column.controls = [
            ft.ListTile(
                leading=ft.Icon(
                    t.voice.icon if t.voice else ft.Icons.AUDIO_FILE_ROUNDED,
                    size=28,
                    color=t.accent,
                ),
                title=ft.Text(t.name, size=14, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                subtitle=ft.Text(t.label, size=12),
                trailing=ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED),
                content_padding=0,
                on_click=lambda _, t=t: page.run_task(load_track, t),
            )
            for t in history
        ]

    # ---------------- Yaratish ----------------
    spinner = ft.ProgressRing(width=20, height=20, stroke_width=2.5, color=ft.Colors.WHITE, visible=False)
    generate_icon = ft.Icon(ft.Icons.AUTO_AWESOME_ROUNDED, color=ft.Colors.WHITE)
    generate_label = ft.Text("Ovoz yaratish", size=16, weight=ft.FontWeight.W_700, color=ft.Colors.WHITE)

    def set_busy(value: bool) -> None:
        nonlocal busy
        busy = value
        spinner.visible = value
        generate_icon.visible = not value
        generate_label.value = "Yaratilmoqda..." if value else "Ovoz yaratish"
        generate_btn.opacity = 0.75 if value else 1
        page.update()

    async def generate() -> None:
        if busy:
            return
        text = resolve_text(text_field.value or "")
        if not text:
            toast("Avval matn yozing yoki shablon tanlang.", error=True)
            return
        chosen, raw_name = voice, (name_field.value or "")
        set_busy(True)
        try:
            saved_path, data = await synthesize(
                text,
                chosen.id,
                int(pitch_slider.value),
                int(rate_slider.value),
                raw_name,
            )
        except (asyncio.TimeoutError, OSError) as exc:
            print(f"Ovoz yaratishda xato: {exc!r}")
            toast("Xizmatga ulanib bo'lmadi. Internetni tekshiring.", error=True)
        except Exception as exc:
            toast(f"Xatolik: {exc}", error=True)
        else:
            new = Track(
                name=saved_path.name,
                path=saved_path,
                size_bytes=len(data),
                voice=chosen,
                data=data,
            )
            history.insert(0, new)
            del history[HISTORY_LIMIT:]
            render_history()
            await load_track(new)
            toast(f"Yangi fayl yaratildi: {saved_path.name}")
        finally:
            set_busy(False)

    generate_btn = ft.Container(
        height=56,
        border_radius=18,
        ink=True,
        gradient=gradient(voice.colors),
        on_click=generate,
        content=ft.Row([generate_icon, spinner, generate_label], alignment=ft.MainAxisAlignment.CENTER),
    )

    # ---------------- Sarlavha ----------------
    def toggle_theme() -> None:
        dark = page.theme_mode == ft.ThemeMode.DARK
        page.theme_mode = ft.ThemeMode.LIGHT if dark else ft.ThemeMode.DARK
        theme_btn.icon = ft.Icons.DARK_MODE_ROUNDED if dark else ft.Icons.LIGHT_MODE_ROUNDED
        page.update()

    async def clear_all() -> None:
        nonlocal track
        if busy:
            return
        await stop_audio()
        track = None
        show_player()
        name_field.value = DEFAULT_NAME
        reset_sliders(refresh=False)
        select_voice(VOICES[0], refresh=False)
        text_field.value = ""
        update_counter()
        page.update()

    theme_btn = ft.IconButton(ft.Icons.LIGHT_MODE_ROUNDED, tooltip="Yorug' / qorong'i", on_click=toggle_theme)

    emblem_src = find_emblem_src()
    if emblem_src:
        emblem_control: ft.Control = ft.Container(
            width=46,
            height=46,
            border_radius=13,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            border=ft.Border.all(1.2, ft.Colors.with_opacity(0.55, GOLD_ACCENT)),
            shadow=ft.BoxShadow(
                blur_radius=14,
                spread_radius=-2,
                color=ft.Colors.with_opacity(0.32, GOLD_ACCENT),
                offset=ft.Offset(0, 4),
            ),
            content=ft.Image(
                src=emblem_src,
                width=46,
                height=46,
                fit=ft.BoxFit.COVER,
                gapless_playback=True,
            ),
        )
    else:
        emblem_control = ft.Container(
            width=46,
            height=46,
            border_radius=13,
            alignment=ft.Alignment.CENTER,
            gradient=gradient(VOICES[0].colors),
            content=ft.Icon(ft.Icons.GRAPHIC_EQ_ROUNDED, color=ft.Colors.WHITE),
        )

    header = ft.Container(
        padding=ft.Padding.only(left=16, right=8, top=8, bottom=8),
        content=ft.Row(
            spacing=12,
            controls=[
                emblem_control,
                ft.Column(
                    spacing=0,
                    expand=True,
                    controls=[
                        ft.Text("Ovoz Studio", size=20, weight=ft.FontWeight.W_800),
                        ft.Text("Matnni ovozga aylantiring", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                ),
                ft.IconButton(ft.Icons.REFRESH_ROUNDED, tooltip="Tozalash", on_click=clear_all),
                theme_btn,
            ],
        ),
    )

    body = ft.Column(
        expand=True,
        scroll=ft.ScrollMode.AUTO,
        spacing=12,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        controls=[
            card(
                text_field,
                ft.Row(
                    [counter, ft.IconButton(ft.Icons.BACKSPACE_OUTLINED, tooltip="Matnni o'chirish", on_click=clear_text)],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                chips,
            ),
            card(heading("Ovoz"), voice_row),
            card(
                heading("Sozlamalar", ft.TextButton("Standart", on_click=reset_sliders)),
                ft.Row([ft.Text("Tezlik", expand=True), rate_value]),
                rate_slider,
                ft.Row([ft.Text("Ohang", expand=True), pitch_value]),
                pitch_slider,
                name_field,
            ),
            history_card,
        ],
    )

    dock = ft.Column(
        spacing=10,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        controls=[player_box, generate_btn],
    )

    page.on_media_change = on_media_change
    page.on_disconnect = cleanup_audio
    page.on_close = cleanup_audio
    render_voices()
    render_history()

    page.add(
        ft.SafeArea(
            expand=True,
            content=ft.Container(
                expand=True,
                alignment=ft.Alignment.TOP_CENTER,
                content=ft.Container(
                    expand=True,
                    max_width=560,
                    content=ft.Column(
                        expand=True,
                        spacing=0,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        controls=[
                            header,
                            ft.Container(body, expand=True, padding=ft.Padding.symmetric(horizontal=12)),
                            ft.Container(dock, padding=12),
                        ],
                    ),
                ),
            ),
        )
    )


if __name__ == "__main__":
    ft.run(main, assets_dir=str(ASSETS_DIR))
