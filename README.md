<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio Logo" width="112" height="112" />
</p>

<h1 align="center">Midio</h1>
<p align="center">
  <strong>Selvhostet Trådløst Hi-Fi-, TV- og Multi-romsenter for Raspberry Pi 3, 4 og 5</strong><br/>
  AirPlay 2 (Lyd + TV-skjermdeling) &bull; Norsk Nettradio &bull; Apple Podcasts &bull; YouTube/DLNA/PC-skjermdeling &bull; FLAC &bull; HomeKit
</p>

---

**Midio** gjør en vanlig Raspberry Pi om til en moderne, headless Hi-Fi-streamer du styrer fra mobil, nettbrett, PC/Mac eller Apple Hjem – helt uten skykontoer, reklame eller eksterne CDN-avhengigheter.

## Høydepunkter

- **Norsk Nettradio:** 40+ verifiserte norske kanaler ferdig innebygd (NRK riks- og distriktskanaler med sanntids programinfo, P4-gruppen, Bauer Media og lokalradio) + søk og ett-klikks import fra **Radio-Browser**.
- **AirPlay 2 begge veier (Mottaker + Multi-rom Utsender):**
  - *Inn:* Send lyd direkte fra iPhone, iPad eller Mac til `Midio` med albumcover og låtinfo.
  - *Ut (Multi-rom):* Strøm radio, podkaster og lokale FLAC-filer synkront fra Midio ut til andre AirPlay 2-høyttalere i huset (HomePod, Sonos, Apple TV, lydplanker) med **ett-klikks Rom-scener** (*Kjøkken + Stue*, *Hele huset* osv.).
- **Apple Podcasts & NRK-podkaster:** Søk direkte i hele **Apple Podcasts-katalogen** (eller lim inn en delingslenke fra iPhone), spol `-15s` / `+30s` og bruk **«Fortsett der du slapp»** på tvers av enheter og rom.
- **Lytt også på enheten du sitter på:** Velg mellom **`Kun Pi / Rom`**, **`Kun her`** (spiller rett i hodetelefonene på mobilen/PC-en du sitter på) eller **`Her + Pi/Rom`**.
- **Lokalt Lossless Musikkbibliotek:** Spill `FLAC`, `ALAC`, `WAV` og `MP3` fra USB-disk eller NAS (`/var/lib/midio/owntone-media`).
- **TV, Video & Trådløs Skjermdeling (HDMI):**
  - *Apple AirPlay TV (`UxPlay`):* Speil skjerm og video fra iPhone, iPad og Mac til HDMI-TV (`Midio TV`).
  - *Android & Windows Cast (DLNA / UPnP):* Send video og lyd fra VLC, BubbleUPnP og Windows *«Cast to Device»* (`gmediarender`).
  - *Send til TV (`yt-dlp` + `mpv` DRM/KMS):* Spill YouTube, åpne NRK/HLS-strømmer (`.m3u8`), Twitch og lokale `.mp4`/`.mkv`-filmer fra NAS i fullskjerm på TV-en (automatisk skalert til `720p H.264` på RPi 3 og `1080p60` på RPi 4/5 – og `0 MB` ekstra RAM når ingen HDMI-skjerm er koblet til).
  - *Trådløs PC/Mac/Linux-skjermdeling i nettleseren:* Del hele skjermen eller et vindu med lyd via `https://midio.local/#tv` uten drivere (erstatter ustabil Wi-Fi Direct Miracast).
- **Spotify Connect, Bluetooth A2DP & Apple HomeKit:** Innebygd `librespot`, låst Bluetooth med 2-minutters paringsvindu og HomeKit-bro for automatiseringer i Apple Hjem.
- **Vekkerklokke, Sleep-timer, DSP & Maskinvare:** Ukedagsalarmer (med myk `fade-in`, valgfri Rom-scene og lokal WAV-reserve ved nettbrudd), 5 DSP/EQ-profiler (inkl. *Nattmodus*), **HDMI-CEC** forsterkerstyring og støtte for fysisk **USB/Bluetooth/GPIO-volumhjul**.

---

## Støttet maskinvare

Midio har innebygd maskinvaretest (`deploy/pi/hw_check.sh`) som automatisk tilpasser minnebruk, swap, PostgreSQL og Gunicorn etter hvilken modell du bruker:

| Enhet | Wi-Fi-støtte | Automatisk Midio-profil |
| :--- | :--- | :--- |
| **Raspberry Pi 4 / 5** (2–8 GB RAM) | **2,4 GHz + 5 GHz** (Wi-Fi 5 / `802.11ac`) | `standard` (Full Hi-Fi-profil) |
| **Raspberry Pi 3B+ / 3A+** | **2,4 GHz + 5 GHz** (Wi-Fi 5 / `802.11ac`) | `rpi3_lowmem` (Auto-swap 1,5 GB + ~420 MB RAM) |
| **Raspberry Pi 3 Model B** *(uten +)* **& Zero 2 W** | **Kun 2,4 GHz** (Wi-Fi 4 / `802.11n`) | `rpi3_lowmem` (Auto-swap 1,5 GB + ~420 MB RAM) |
| **Windows, macOS og Linux** (Docker) | Maskinens nettverk | Simulator lokalt på `http://127.0.0.1:8080` |

> **Viktig om Wi-Fi på Raspberry Pi:**
> - Har du en vanlig **Raspberry Pi 3 Model B** (fra 2016, uten `+`) eller **Pi Zero 2 W**, støtter radioen **kun 2,4 GHz** og **WPA2**. Hvis Wi-Fi-nettverket (SSID) kun sender på **5 GHz** (eller krever ren **WPA3**), vil Pi-en ikke se nettverket i det hele tatt.
> - **RPi 3B+, 4 og 5** støtter 5 GHz (Wi-Fi 5), men ingen Raspberry Pi støtter 6 GHz ennå, og på 5 GHz anbefales **WPA2** (eller *WPA2/WPA3* blandet modus) samt standardkanaler (`36–48`) fremfor høye DFS-radarkanaler.

*Lydutganger som støttes ut av boksen:* I2S DAC HAT (HiFiBerry, IQaudio, Allo), USB-DAC, HDMI (med HDMI-CEC) og 3,5 mm analog utgang.

---

## Kom i gang på Raspberry Pi (Windows, macOS og Linux)

Du trenger **verken skjerm eller tastatur** koblet til Raspberry Pi-en. Velg metoden som passer maskinen din best:

### Metode 1: Enklest fra Windows, macOS og Linux (med Raspberry Pi Imager)

Dette fungerer helt likt enten du sitter på **Windows 10/11**, **Mac** eller **Linux**:

#### Steg 1 – Skriv SD-kort med Wi-Fi og SSH ferdig påslått
1. Last ned og åpne gratisprogrammet **[Raspberry Pi Imager](https://www.raspberrypi.com/software/)** (finnes for Windows, macOS og Linux).
2. Velg:
   - **Device:** Din Raspberry Pi (`Raspberry Pi 3`, `4` eller `5`)
   - **OS:** *Raspberry Pi OS (other)* &rarr; **Raspberry Pi OS Lite (64-bit)**
   - **Storage:** SD-kortet ditt (minst 8 GB)
3. Klikk **Next** &rarr; **Edit Settings**:
   - **Set hostname:** `midio`
   - **Set username and password:** Brukernavn `pi` + ønsket passord
   - **Configure wireless LAN:** Skriv inn Wi-Fi-navn (SSID), passord og landskode `NO`
   - Under fanen **Services**: Huk av **Enable SSH** (Use password authentication)
4. Klikk **Save** &rarr; **Yes** for å skrive kortet. Sett SD-kortet i Pi-en og sett i strømkabelen. Vent ca. 1–2 minutter mens den kobler seg på Wi-Fi.

#### Steg 2 – Installer Midio med én kommando

Åpne **PowerShell** (Windows), **Terminal** (macOS) eller **Terminal** (Linux) i mappen der du har Midio-koden på maskinen din, og kjør:

**På Windows (PowerShell):**
```powershell
scp -r . pi@midio.local:/tmp/midio
ssh pi@midio.local "sudo rm -rf /opt/midio && sudo mv /tmp/midio /opt/midio && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
```

**På macOS eller Linux (Terminal):**
```bash
tar --exclude="./build" --exclude="./node_modules" --exclude="./.git" -czf - . | ssh pi@midio.local "sudo mkdir -p /opt/midio && sudo tar -C /opt/midio -xzf - && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
```

*(Har du klonet repoet direkte inne på selve Pi-en over SSH, kjører du bare `sudo bash deploy/pi/setup_pi.sh`).*

#### Steg 3 – Ferdig!
Åpne **`http://midio.local`** i nettleseren på mobil eller PC:
- Standard Admin-PIN er **`1234`** (bytt den under **Innstillinger &rarr; Sikkerhet**).
- På **iPhone (Safari)** eller **Android (Chrome)**: Trykk *Del / Meny &rarr; Legg til på Hjem-skjerm* for å bruke Midio som en fullskjerms mobilapp med eget ikon!

---

### Metode 2: 100 % automatisk «Zero-Touch» SD-kort (Windows & Linux)

På både **Windows 10/11** og **Linux** kan du bygge og skrive et fiks ferdig SD-kort der Wi-Fi (kryptert 256-bit WPA-PSK), SSH-bruker (`$6$` SHA-512), lokal SSH-nøkkel, Admin-PIN og hele Midio er bakt rett inn på forhånd – slik at Raspberry Pi-en installerer og starter alt **helt av seg selv** første gang den får strøm:

**På Windows 10 / 11 (dobbeltklikk eller kjør i PowerShell / CMD):**
```powershell
.\deploy\pi\prepare_sd_image.bat
```
*(Eller direkte i PowerShell: `powershell -ExecutionPolicy Bypass -File .\deploy\pi\prepare_sd_image.ps1`. Skriptet ber automatisk om Administrator-tilgang ved skriving til kortet og krever ingen tredjepartsverktøy for WPA-PSK eller Linux SHA-512-hashing).*

**På Linux:**
```bash
sudo bash deploy/pi/prepare_sd_image.sh
```

Begge skriptene laster automatisk ned siste offisielle Raspberry Pi OS Lite (64-bit) dersom du ikke oppgir en lokal `.img`/`.img.xz`-fil, og har en **7-lags sikkerhetssperre mot skriving til feil disk**:
1. **Låser ute system- og arbeidsdisker** (`C:`, `/`, `/home`, `/Data`, EFI, Recovery, LVM/LUKS/BitLocker).
2. **Låser ute interne busser** (`NVMe`, `SATA`, `RAID`, `SAS`, `Virtual`) – kun ekte `SD`/`MMC`/flyttbar `USB` tillates.
3. **256 GB størrelsessperre** som automatisk beskytter tilkoblede eksterne USB-harddisker og backup-SSD-er (`500 GB+`).
4. **Interaktiv `[D]` Innsettings-detektor** (*«Ta ut og sett inn SD-kortet»*) + full oversikt over blokkerte disker og eksisterende volumnavn.
5. **Kun nummerert meny + enhetsspesifikk bekreftelse** (`SKRIV DISK 2` på Windows / `SKRIV mmcblk0` på Linux – ingen fritekst-skrivefeil).
6. **Maskinvare-revalidering (TOCTOU)** av serienummer og eksakt byte-størrelse rett før skriving.
7. **5 sekunders `Ctrl+C`-nedtelling** før første sektor berøres.

---

## Prøv Midio på din egen PC eller Mac først (uten Raspberry Pi)

Vil du teste hele brukergrensesnittet, nettradioen, Apple Podcasts-søket og simulatoren på din egen maskin før du setter opp en Raspberry Pi? Alt du trenger er **Docker Desktop** (Windows/macOS) eller **Docker Engine** (Linux).

### Windows (PowerShell) / macOS (Terminal) / Linux:
```bash
docker compose -f docker-compose.dev.yml up -d --build
```

Åpne deretter **`http://127.0.0.1:8080`** i nettleseren:
- Test avspilling (velg **`Kun her`** under *Lyd på denne enheten* for å høre radio og podkaster rett på PC/Mac!).
- Logg inn i **Admin** (PIN: `1234`) for å teste vekkerklokker, rom-scener, Radio-Browser-import og simulator-knappene for innkommende AirPlay 2 / Spotify / Bluetooth.

For å stoppe lokal teststakk igjen:
```bash
docker compose -f docker-compose.dev.yml down
```

---

## Hverdagsbruk, Oppdateringer & Ekstrautstyr

### Rull ut oppdateringer til kjørende Raspberry Pi
- **Fra macOS / Linux (eller Git Bash / WSL på Windows):**
  ```bash
  bash deploy/pi/deploy_update.sh pi@midio.local
  ```
- *(Beholder database, favoritter, lagrede podkastposisjoner, alarmer og HomeKit-paring).*

### Kjør maskinvare- og RPi 3/4/5-helsesjekk
Du kan kjøre maskinvaretesten direkte under **Innstillinger &rarr; Lyd, BT & HomeKit &rarr; Kjør maskinvaretest** i nettleseren, eller fra kommandolinjen på Pi-en:
```bash
bash /opt/midio/deploy/pi/hw_check.sh
```

### Legg til egne FLAC / MP3-filer eller koble til NAS
Legg musikkfiler (eller monter en SMB/NFS-mappe fra NAS) i:
```text
/var/lib/midio/owntone-media
```
Klikk **Innstillinger &rarr; Skann bibliotek på nytt**, så dukker låtene opp under fanen **Lokalt Bibliotek**.

### Fysisk Volumhjul
Plugg inn et hvilket som helst trådløst eller kablet **USB / Bluetooth HID-volumhjul** i Pi-en – Midio lytter automatisk til volum opp/ned, mute og play/pause (ingen oppsett nødvendig). Har du en fysisk **GPIO Rotary Encoder (`KY-040`)**, kan du aktivere den og velge BCM-pinner direkte i Admin-panelet.

---

## Sikkerhet & Arkitektur (Zero Trust)

- **100 % Self-Hosted & Offline-robust:** Null CDN-lenker, null Bootstrap, null eksterne fonter. All Tailwind CSS kompileres lokalt under bygg, og kanallogoer/podkast-covere caches lokalt på Pi-en med magic-byte-verifisering.
- **Herdet nettverk & containere:** `read_only: true` filsystem i containere, `cap_drop: ALL`, `no-new-privileges:true`, isolert internt databasenettverk (`internal: true`), streng Content-Security-Policy (`'self'`), parameteriserte PostgreSQL-spørringer, CSRF-beskyttelse, SSRF/XXE-vern og OwnTone låst til `localhost`.
