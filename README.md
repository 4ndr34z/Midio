# Midio – Webbasert Trådløst Hi-Fi-senter for Raspberry Pi 4 / 5

Et headless, selvhostet lydsenter for **Raspberry Pi 4 / 5**, styrt fra mobil, nettbrett, PC og **Apple HomeKit**.

## Funksjoner

- **Norsk Nettradio:** Ferdig kuratert katalog med 40+ verifiserte norske kanaler (NRK riks- og distriktssendinger med sanntids programinfo, P4-gruppen, Bauer Media og lokalradio) + ett-klikks søk og import fra **Radio-Browser** med lokal logocache.
- **AirPlay 2:** Full støtte for multi-rom og metadata/albumcover via `nqptp` + `shairport-sync`.
- **Apple HomeKit:** Vises både som AirPlay 2-høyttaler og som `Midio Bro` (`HAP-python`) i Apple Hjem-appen, slik at Hjem-automatiseringer kan skru av/på radio og velge favorittkanaler.
- **Spotify Connect:** Direkte strømming fra Spotify-appen via `librespot`.
- **Bluetooth A2DP (Zero Trust):** Usynlig til vanlig – kun parede enheter kan spille, mens nye mobiler kobles til via et tidsbegrenset 2-minutters paringsvindu i Admin-panelet.
- **«Sist startet vinner»:** Automatisk overtakelse og frigjøring mellom Nettradio, AirPlay 2, Spotify Connect, Bluetooth og Vekkerklokke.
- **Vekkerklokke & Sleep-timer:** Ukedagsalarmer med myk volum-opptrapping (`fade-in`) og innebygd lokal vekketone dersom internett skulle være nede om morgenen, samt nedtellingsbasert sleep-timer (`15/30/60/90 min`).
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
