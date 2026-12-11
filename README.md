# Midio – Webbasert Trådløst Hi-Fi-senter for Raspberry Pi 3 / 4 / 5

Et headless, selvhostet lydsenter for **Raspberry Pi 3 (3B / 3B+ / 3A+), Pi Zero 2 W, Pi 4 og Pi 5**, styrt fra mobil, nettbrett, PC og **Apple HomeKit**. Inkluderer automatisk maskinvaretest (`deploy/pi/hw_check.sh` og i Admin-panelet) som selvjusterer minne, swap, PostgreSQL og Gunicorn etter om den kjører på en 1 GB RPi 3 eller en 4/8 GB RPi 4/5.

## Funksjoner

- **Norsk Nettradio:** Ferdig kuratert katalog med 40+ verifiserte norske kanaler (NRK riks- og distriktssendinger med sanntids programinfo, P4-gruppen, Bauer Media og lokalradio) + ett-klikks søk og import fra **Radio-Browser** med lokal logocache.
- **AirPlay 2 Mottaker & Multi-rom Utsender:** Mottar AirPlay 2 med albumcover (`nqptp` + `shairport-sync`) og kan strømme radio, podkaster og lokalt bibliotek synkront ut til andre AirPlay 2-høyttalere i huset (`OwnTone`) med **ett-klikks Rom-scener** (f.eks. *Kjøkken + Stue*, *Hele huset*).
- **Norske & Internasjonale Podkaster + Apple Podcasts-søk:** Innebygd søk i hele **Apple Podcasts-katalogen** (samt støtte for delingslenker fra iPhone), NRK-podkastkatalog og RSS-strømmer med lokal cover-caching, `-15s` / `+30s` spoling og «Fortsett der du slapp» i PostgreSQL.
- **Lokalt Lossless Musikkbibliotek:** Spill FLAC, ALAC, WAV og MP3 direkte fra USB-disk eller NAS montert i `/var/lib/midio/owntone-media` – lokalt på DAC eller ut på AirPlay 2 Multi-rom.
- **Lytt direkte på enheten du sitter på (Mobil / PC):** Egen velger i spilleren (*Kun Pi / Rom*, *Kun her*, *Her + Pi/Rom*) som strømmer radio, podkaster og lokale FLAC/WAV/MP3-filer direkte til nettleseren/hodetelefonene dine via Midios lokale `'self'`-endepunkt (`/api/player/browser-stream`).
- **Fullskjerms Mobil-PWA, Sanntids Push (SSE) & Låseskjerm:** Installerbar som app på iOS/Android (`/manifest.webmanifest`), øyeblikkelig statusoppdatering uten polling (`/api/player/events`) og Media Session-kontroller på låseskjermen.
- **DSP Equalizer / Nattmodus & HDMI-CEC:** 5 innebygde lydprofiler (*Direkte*, *Varm*, *Tale*, *Nattmodus*, *Fylde*) via `mpv` Lavfi, samt automatisk HDMI-CEC vekking/standby av tilkoblet forsterker eller TV (`cec-ctl`).
- **Fysisk Volumhjul & Hurtigknapp:** Plug-and-play støtte for USB- og Bluetooth HID-volumhjul (`/dev/input/event*`) samt konfigurerbar GPIO Rotary Encoder (`KY-040`) på Raspberry Pi 40-pins header.
- **Apple HomeKit:** Vises både som AirPlay 2-høyttaler og som `Midio Bro` (`HAP-python`) i Apple Hjem-appen, slik at Hjem-automatiseringer kan skru av/på radio og velge favorittkanaler.
- **Spotify Connect:** Direkte strømming fra Spotify-appen via `librespot`.
- **Bluetooth A2DP (Zero Trust):** Usynlig til vanlig – kun parede enheter kan spille, mens nye mobiler kobles til via et tidsbegrenset 2-minutters paringsvindu i Admin-panelet.
- **«Sist startet vinner»:** Automatisk overtakelse og frigjøring mellom Nettradio, Podkast, Lokalt Bibliotek, AirPlay 2, Spotify Connect, Bluetooth og Vekkerklokke.
- **Vekkerklokke (med Rom-scene) & Sleep-timer:** Ukedagsalarmer som kan vekke enten lokal Pi eller en valgt AirPlay 2 Rom-scene med myk volum-opptrapping (`fade-in`) og lokal WAV-reserve ved nettverksbrudd, samt nedtellingsbasert sleep-timer (`15/30/60/90 min`).
- **Fleksibel lydutgang:** Bytt mellom I2S DAC HAT (HiFiBerry/IQaudio), USB-DAC, HDMI og 3,5 mm utgang direkte i Admin-panelet.
- **100 % Self-Hosted & Herdet:** Python (Flask), PostgreSQL 16, Nginx med streng CSP (`'self'`) og 100 % lokalt kompilert Tailwind CSS (null CDN, null Bootstrap, null eksterne fonter).

---

## 1. Test lokalt på Linux-PC (Simulator-modus)

Start hele stakken (PostgreSQL, `midio-hostd` i simulator-modus, Flask og Nginx) bundet lokalt til `127.0.0.1:8080`:

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

Åpne `http://127.0.0.1:8080` i nettleseren:
- Avspilling, kanalbytte, volum og sleep-timer er åpent.
- Klikk **Admin** (standard PIN i dev: `1234`) for å teste lydutgangsvelger, Bluetooth-paring, vekkerklokke (inkl. test av offline fallback-lyd), Radio-Browser-import, HomeKit-kode og simulator-knappene for AirPlay 2 / Spotify / Bluetooth.

---

## 2. Headless SD-kort til Raspberry Pi 4 / 5 (Sett Wi-Fi og nettverk før skriving)

Du trenger verken skjerm, tastatur eller nettverkskabel på Pi-en. Kjør klargjøringsskriptet på Linux-PC-en din **før** du skriver bildefilen til SD-kortet:

```bash
sudo bash deploy/pi/prepare_sd_image.sh
```

*(Har du allerede lastet ned en Raspberry Pi OS Lite 64-bit `.img.xz`-fil, kan du sende stien som argument: `sudo bash deploy/pi/prepare_sd_image.sh ~/Nedlastinger/raspios-lite-arm64.img.xz` – ellers laster skriptet ned nyeste 64-bit image for deg).*

Skriptet spør interaktivt etter:
1. **Wi-Fi SSID og passord** (konverteres umiddelbart til 256-bit WPA-PSK hash med `wpa_passphrase` – lagres aldri i klartekst).
2. **DHCP eller Statisk IP** + vertsnavn (standard `midio` &rarr; `http://midio.local`).
3. **SSH-bruker, passord** (`SHA-512` hash) og eventuell lokal SSH-nøkkel (`~/.ssh/*.pub`).
4. **Midio Admin-PIN** for web-grensesnittet.

Det produserer en komplett oppstartsklar bildefil (`build/midio-sdcard-ready.img`) der både Wi-Fi/nettverk (støtter både Bookworm `custom.toml` og Trixie `cloud-init`), hele Midio (`/opt/midio`) og automatisk førstegangs-oppsett (`midio-firstboot.service`) er bakt inn – og tilbyr deretter trygg skriving til SD-kortet.

### Alternativ: Manuelt oppsett på en allerede kjørende Raspberry Pi

Hvis du allerede har en kjørende Raspberry Pi OS (64-bit), kopier prosjektet til `/opt/midio` og kjør:

```bash
sudo bash deploy/pi/setup_pi.sh
```

Skriptet konfigurerer automatisk Avahi (`http://midio.local`), PipeWire, Bluetooth, AirPlay 2, Spotify Connect, Apple HomeKit-broen og starter den herdede Docker Compose-stakken på port `80`.
