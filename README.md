# Ovoz Studio — APK yig'ish uchun tayyor loyiha

Bu papka `flet build apk` orqali Android **`.apk`** fayl olish uchun to'liq tayyorlangan:
- `main.py` — ilova kodi
- `pyproject.toml` — Android paket nomi (`uz.ovozstudio`), `INTERNET` ruxsati va bog'liqliklar
- `assets/icon.png` — 1024x1024 PNG ilova ikonkasi (emblemangizdan tayyorlangan)
- `.github/workflows/build_apk.yml` — kompyuterga Flutter/Android SDK o'rnatmasdan, GitHub'da bepul `.apk` yig'ish fayli

## 1-usul (Eng oson): GitHub orqali bepul APK olish

Kompyuteringizga og'ir dasturlarni o'rnatish shart emas:
1. [github.com](https://github.com) da yangi **repository** yarating (masalan, `ovoz-studio`).
2. Shu papka ichidagi **barcha** fayl va papkalarni (`.github` papkasi bilan birga) repository'ga yuklang (`git push`).
3. GitHub'dagi **Actions** bo'limiga kiring → **Build Android APK** ishga tushadi (5–10 daqiqa).
4. Tugagach, **Artifacts** bo'limidan **`Ovoz-Studio-APK`** ni yuklab oling va ichidagi `.apk` faylni telefoningizga o'rnating.

## 2-usul: O'z kompyuteringizda APK yig'ish

PowerShell'da shu papkaga kirib:
```powershell
pip install "flet[all]>=1.1,<2"
flet build apk --yes
```
Tayyor `.apk` fayl `build/apk/` papkasida paydo bo'ladi.
