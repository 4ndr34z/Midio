<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="108" height="108" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett, trådløst lyd- og TV-anlegg for hele hjemmet.</strong><br/>
  Norsk Nettradio &bull; AirPlay 2 &amp; Multi-rom &bull; Spotify Connect &bull; Apple Podcasts &bull; Bluetooth &bull; Trådløs TV
</p>

---

Har du en god høyttaler, en eldre stereo-forsterker eller en TV du ønsker å gjøre moderne og trådløs? **Midio** forvandler en Raspberry Pi (3, 4 eller 5) til en rask og brukervennlig mediespiller som hele familien kan styre rett fra mobilen, nettbrettet eller PC-en – helt uten apper fra App Store, brukerkontoer, abonnementer eller reklame.

---

## Hva får du med Midio?

### Radio, Podkast og Musikk
- **Alle norske radiokanaler innebygd:** Over 40 kanaler klare fra start (NRK riks- og distriktskanaler med sanntids programinfo, P4-gruppen, Radio Norge og lokalradio) – pluss innebygd søk for å legge til hundrevis av flere med ett klikk.
- **Apple Podcasts & NRK-podkaster:** Søk i hele Apple Podcasts-katalogen (eller lim inn en lenke fra iPhone), spol `-15s` / `+30s` og fortsett automatisk akkurat der du slapp.
- **AirPlay 2, Spotify Connect & Bluetooth:** Spill direkte fra iPhone, iPad, Mac, Android og PC. Den siste kilden du starter tar automatisk over – du slipper å bytte inngang manuelt.
- **Eget musikkbibliotek:** Spill av din egen musikksamling (`FLAC`, `WAV`, `ALAC`, `MP3`) fra minnepenn, USB-disk eller hjemmeserver (NAS).

### Multi-rom i hele huset
- **Spill til andre høyttalere:** Send nettradio, podkaster eller lokal musikk fra Midio videre til andre **AirPlay 2-høyttalere** i huset (HomePod, Sonos, Apple TV, lydplanker – eller flere Midio-enheter!).
- **Rom-scener med ett trykk:** Lagre favorittkombinasjoner som *«Kjøkken + Stue»* eller *«Hele huset»* med individuelt volum per rom.
- **Lytt også på mobilen/PC-en du sitter på:** Velg *«Kun her»* for å høre lyden rett i hodetelefonene på mobilen eller laptopen, eller *«Her + Rom»* for begge deler.

### Trådløs TV & Video (via HDMI)
Kobler du Raspberry Pi-en til en TV eller projektor med HDMI, fungerer den også som trådløs TV-mottaker:
- **Apple AirPlay TV:** Speil skjermen og send video trådløst fra iPhone, iPad og Mac.
- **Android & Windows Cast (DLNA):** Send video fra apper som VLC og Windows *«Cast to Device»*.
- **YouTube, Nett-TV & Skjermdeling:** Lim inn en YouTube- eller videolenke for fullskjermsavspilling på TV-en, eller del PC-/Mac-skjermen trådløst rett fra nettleseren.

### Smarte hverdagsfunksjoner
- **Vekkerklokke & Innsovningstimer:** Våkn mykt til favorittkanalen på valgte ukedager (med innebygd vekketone i reserve dersom internett skulle være nede) – og bruk *Sleep-timer* med myk nedtoning om kvelden.
- **Lydprofiler (EQ) & Nattmodus:** Bytt raskt mellom *Direkte*, *Varm*, *Tale* (perfekt for nyheter og podkast), *Nattmodus* og *Fylde*.
- **Apple Hjem & Fysisk volumhjul:** Dukker opp i Apple Hjem for automatiseringer, og støtter trådløse/kablede USB- og Bluetooth-volumhjul rett ut av esken.

---

## Kom i gang på 5 minutter

Du trenger **verken skjerm, mus eller tastatur** koblet til Raspberry Pi-en.

### Alternativ 1: Ferdig «Sett i strøm»-kort (Windows & Linux – enklest!)

Midio har en innebygd veiviser som laster ned operativsystemet, setter opp Wi-Fi-nettverket ditt på forhånd og legger inn hele Midio på SD-kortet for deg.

1. Sett et microSD-kort (minst 8 GB) i PC-en.
2. Start veiviseren:
   - **På Windows 10 / 11:** Dobbeltklikk på **`deploy\pi\prepare_sd_image.bat`** *(eller kjør `.\deploy\pi\prepare_sd_image.bat` i PowerShell)*.
   - **På Linux:** Kjør `sudo bash deploy/pi/prepare_sd_image.sh` i terminalen.
3. Følg spørsmålene på skjermen (Wi-Fi-navn, Wi-Fi-passord og ønsket PIN-kode for innstillinger).
   - *Trygt mot feilvalg:* Skriptet låser automatisk ute PC-ens egne harddisker og store USB-backupdisker, og har en egen funksjon som gjenkjenner kortet når du setter det inn.
4. Flytt SD-kortet til Raspberry Pi-en og sett i strømkabelen.
   - Første oppstart bruker ca. **6–10 minutter** mens Midio gjør seg klar i bakgrunnen.
5. Åpne **`http://midio.local`** i nettleseren på mobil eller PC!

---

### Alternativ 2: Fra Mac (eller med Raspberry Pi Imager)

1. Åpne gratisprogrammet **[Raspberry Pi Imager](https://www.raspberrypi.com/software/)** og velg **Raspberry Pi OS Lite (64-bit)** og SD-kortet ditt.
2. Klikk **Edit Settings** før du skriver kortet:
   - **Hostname:** `midio`
   - **Username / Password:** Brukernavn `pi` + valgt passord
   - **Wireless LAN:** Ditt Wi-Fi-navn, passord og land `NO`
   - Under fanen **Services**: Kryss av for **Enable SSH**
3. Sett kortet i Pi-en, koble til strøm og vent 1–2 minutter. Kjør deretter i **Terminal** fra Midio-mappen:
   ```bash
   tar --exclude="./build" --exclude="./node_modules" --exclude="./.git" -czf - . | ssh pi@midio.local "sudo mkdir -p /opt/midio && sudo tar -C /opt/midio -xzf - && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
   ```
4. Åpne **`http://midio.local`** når installasjonen er ferdig!

> **Tips for mobil:** Åpne `http://midio.local` i Safari (iPhone) eller Chrome (Android) og velg **«Legg til på Hjem-skjerm»** – da får du Midio som en fullskjerms app med eget ikon!

---

## Slik bruker du Midio i hverdagen

| Hva du vil gjøre | Slik gjør du det |
| :--- | :--- |
| **Høre på radio eller podkast** | Åpne `http://midio.local`, trykk på en kanal eller søk opp en podkast. Klikk `★` for å feste favorittene dine øverst. |
| **Spille via AirPlay 2 eller Spotify** | Velg **Midio** i AirPlay-menyen på iPhone/Mac eller under enheter i Spotify-appen. |
| **Koble til med Bluetooth** | Gå til **Innstillinger (Admin) &rarr; Start paring (2 min)** første gang du parer telefonen. Etter det kobler telefonen til med ett trykk (Bluetooth er skjult til vanlig så ikke naboer kobler seg på). |
| **Spille i flere rom samtidig** | Huk av høyttalerne du vil ha med under **AirPlay 2 Multi-rom** i spillerpanelet – eller trykk **`+ Lagre aktive rom`** for å lage en fast hurtigknapp. |
| **Dele PC-skjerm til TV** | Åpne `https://midio.local/#tv` (godkjenn lokal tilkobling første gang) og trykk **Del skjerm til TV**. |

---

## Hvilken Raspberry Pi passer?

Midio tilpasser seg automatisk modellen du bruker:

| Modell | Trådløst nett (Wi-Fi) | Passer til |
| :--- | :--- | :--- |
| **Raspberry Pi 4 eller 5** (2–8 GB) | **2,4 GHz og 5 GHz** | Full pakke inkl. 1080p TV-video og raskest respons |
| **Raspberry Pi 3 Model B+** | **2,4 GHz og 5 GHz** | All lyd, radio, podkast, multi-rom og 720p TV-video |
| **Raspberry Pi 3 Model B** *(fra 2016)* **& Zero 2 W** | **Kun 2,4 GHz** *(WPA2)* | All lyd, radio, podkast, multi-rom og 720p TV-video |

> **Greit å vite om Wi-Fi:** Eldre *Raspberry Pi 3 Model B* (uten `+`) og *Pi Zero 2 W* har kun 2,4 GHz-antenne. Har du et hjemmenett som kun sender på 5 GHz, bruk et 2,4 GHz-nettverk (eller nettverkskabel) for disse modellene.
>
> **Lydutganger som støttes:** Vanlig 3,5 mm AUX-kabel, USB-lydkort/DAC, HDMI til TV/receiver og Hi-Fi DAC-kort (HiFiBerry, IQaudio, Allo).

---

## Prøv Midio på din egen PC eller Mac først

Har du **Docker Desktop** installert, kan du teste hele Midio på maskinen din før du setter opp en Raspberry Pi:

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

Åpne **`http://127.0.0.1:8080`** i nettleseren (velg **«Kun her»** under *Lyd på denne enheten* for å høre lyden rett på PC/Mac, og bruk PIN **`1234`** for Innstillinger). Stopp igjen med `docker compose -f docker-compose.dev.yml down`.

---

## Vedlikehold & Egen musikk

- **Oppdater med ett klikk i nettleseren:** Åpne **Innstillinger (Admin) &rarr; Oppdatering &rarr; Oppgrader nå** (eller slå på *Automatisk nattlig oppdatering*). Beholder favoritter, alarmer og innstillinger – med automatisk tilbakerulling dersom noe skulle feile. *(Fra terminal kan du også kjøre `bash deploy/pi/deploy_update.sh pi@midio.local`).*
- **Legg inn egne musikk- eller videofiler:** Kopier filer (eller koble til en delt NAS-mappe) til `/var/lib/midio/owntone-media` på Pi-en, og trykk **Skann bibliotek på nytt** under Innstillinger.
- **Flere Midio-enheter i samme hus:** Gi hver Pi sitt eget navn i veiviseren (f.eks. `stue` og `kjokken`), så får de hver sin adresse (`http://stue.local`, `http://kjokken.local`) og kan strømme lyd synkront til hverandre.

---

## Personvern & Teknologi (under panseret)

- **100 % lokalt og privat:** Ingen skytjenester, ingen sporing og ingen eksterne CDN-avhengigheter – alt av grensesnitt, ikoner og kanallogoer lagres og kjøres lokalt på enheten din.
- **Bygget for å stå på døgnet rundt:** Isolerte Docker-containere (Python/Flask, PostgreSQL, Nginx med HTTP/HTTPS og OwnTone), innebygd maskinvare- og strømsjekk, samt lokal nødbuffer for vekkerklokken.
