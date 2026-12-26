<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Midio" width="108" height="108" />
</p>

<h1 align="center">Midio</h1>

<p align="center">
  <strong>Gjør en Raspberry Pi om til et komplett lyd-, kino-, radio-, lydbok- og smarthjemsystem for hjemmet, hytta og møterommet.</strong>
</p>

<p align="center">
  <a href="#slik-kommer-du-i-gang">Kom i gang</a> &nbsp;&bull;&nbsp;
  <a href="#oversikt--alt-i-én-boks">Oversikt</a> &nbsp;&bull;&nbsp;
  <a href="#bruksmanual">Bruksmanual</a> &nbsp;&bull;&nbsp;
  <a href="#wireguard-vpn--gateway-for-andre-enheter">WireGuard &amp; Gateway</a> &nbsp;&bull;&nbsp;
  <a href="#usb-over-ethernet--del-og-bruk-usb-utstyr-på-tvers-av-rom">USB over Ethernet</a> &nbsp;&bull;&nbsp;
  <a href="#innebygd-nfs-nas--del-lokal-lagring-og-usb-disker-på-nettverket">Innebygd NAS &amp; Flåte</a> &nbsp;&bull;&nbsp;
  <a href="#hvilken-raspberry-pi-passer">Maskinvare</a> &nbsp;&bull;&nbsp;
  <a href="#test-midio-på-pc-eller-mac">Prøv på PC/Mac</a>
</p>

---

Har du gode høyttalere, en stereo-forsterker, trådløse høyttalere eller en TV du vil gi nytt liv? **Midio** forvandler en Raspberry Pi til en rask og brukervennlig mediesentral som hele husstanden styrer fra mobilen, nettbrettet, PC-en – eller direkte med den vanlige **TV-fjernkontrollen**.

Alt kjører lokalt hos deg, helt uten apper fra App Store, brukerkontoer, abonnementer, skybinding eller reklame. Grensesnittet støtter både **norsk og engelsk** (`NO | EN`) med øyeblikkelig språkbytte.

<p align="center">
  <img src="docs/midio-arkitektur.jpg" alt="Midio – Oversikt" width="100%" />
</p>

---

## Oversikt – alt i én boks

| Område | Hva du får |
| :--- | :--- |
| **Utseende & Startside** | **5 valgbare temaer** (*Spatial*, *Nordic*, *Hi-Fi Rack*, *Roon* og *Bento*). Tilpass hvilke kort og menyfaner som vises på hver skjerm – utstyr som ikke er koblet til skjules automatisk. |
| **Radio, DAB+ & Podkast** | Direkteradio fra 25+ land med låtnavn og cover. Se hva som går *akkurat nå* på NRK og trykk **«⟲ Fra start»** for å høre programmet fra begynnelsen. Støtter også ekte **DAB+ og FM via USB-antenne** helt uten internett, samt søk i NRK- og Apple-podkaster. |
| **Multi-rom & Romlyd** | Spill synkront til AirPlay 2-rom, Bluetooth-høyttalere, TV, forsterker og flere Midio-bokser samtidig. Innebygd **12-sekunders romkalibrering** med mobilmikrofon, **10-bånds EQ per høyttaler** og eget **2.1 subwoofer-delefilter**. |
| **Lydbøker & Offline-reise** | Eget lydbokbibliotek med kapitler, hastighetsvalg, egne lytteprofiler per familiemedlem og nedlasting til mobilen for **offline-lytting på fly eller hytte**. Du kan også lese inn fysiske lydbok-CD-er rett i arkivet. |
| **Musikk, Vinyl & CD** | Spill musikk fra lokal lagring eller nettverksdisk (NAS), **AirPlay 2**, **Spotify Connect** og **Bluetooth**. Koble til **platespiller** (starter automatisk når du senker stiften, gjenkjenner LP-cover og kan ta opp plater/kassetter) eller et **USB CD-drev** (spill direkte eller lagre CD-en i biblioteket). |
| **Film, Serier & DVD-kino** | Spill filmer, serier og fysiske **DVD-plater** på TV-en eller strøm direkte til mobil og nettbrett med undertekster. Kan også lagre DVD-filmer til biblioteket og dempe stuebelysningen automatisk når filmen starter. |
| **TV, Veggpanel & Møterom** | Styr kanaler med TV-fjernkontrollen, vis Yr-vær, kalender og bildekarusell på TV-en, sett opp fast **veggpanel (`/panel`)** eller **fest-jukebox (`/jukebox`)** med QR-kode for gjester, og del skjerm trådløst fra Mac, iPhone, Windows og nettleser (`/cast`). |
| **Smarthjem & Musikklys** | Kobles direkte til **Home Assistant**, **Philips Hue**, **Twinkly**, **WLED** og **Apple HomeKit**. Velg ferdige romstemninger, synkroniser lyset i takt med musikken, eller bruk innebygd **Hus-Intercom** med norsk stemme. |
| **WireGuard VPN & Gateway** | Last inn en ferdig WireGuard `.conf`-fil på sekunder – og la gjerne andre enheter på lokalnettet (som Apple TV, Smart-TV eller PC) bruke Midio som sin **VPN-Gateway** uten ekstra apper. |
| **USB over Ethernet** | Del og bruk fysisk USB-utstyr (som CD/DVD-spiller, DAB+-antenne eller platespiller) på tvers av rom mellom Midio-bokser og maskiner på lokalnettet eller over WireGuard – med 1-klikks rombytte og automatisk gjenoppkobling. |
| **Innebygd NAS & «Del i flåte»** | Del boksens lokale lagring og tilkoblede USB-harddisker/minnepenner som **NAS over NFS**, og huk av **`Del i flåte`** slik at NAS-biblioteker (filmer, lydbøker, musikk) og USB-utstyr kobles opp automatisk på alle Midio-bokser i huset. |
| **Selvhelbredende App & Drift** | Utviklet for nettbrett og veggpaneler som står på døgnet rundt – rydder selv bort feilmeldinger ved korte Wi-Fi-brudd, og holder lagringsplassen ren automatisk ved både manuelle og nattlige oppdateringer. |

---

## Slik kommer du i gang

Du trenger **verken skjerm, mus eller tastatur** koblet til Raspberry Pi-en under oppsettet.

### Alternativ 1: Automatisk SD-kortbygger (Windows & Linux – enklest)

Veiviseren laster ned operativsystemet, setter opp Wi-Fi, land, enhetsnavn og legger inn Midio ferdig på minnekortet.

1. Sett et microSD-kort (minst 8 GB) i PC-en.
2. Start veiviseren:
   - **Windows 10 / 11:** Dobbeltklikk på `deploy\pi\prepare_sd_image.bat`
   - **Linux:** Kjør `sudo bash deploy/pi/prepare_sd_image.sh` i terminalen
3. Fyll inn ønsket enhetsnavn (f.eks. `midio`, `stue`, `kjokken` eller `hytte`), landskode (f.eks. `NO`), Wi-Fi og ønsket Admin-PIN.
4. Sett kortet i Raspberry Pi-en og koble til strøm. Første oppstart klargjør alt automatisk på ca. **6–10 minutter** (fremdriften vises på TV-en dersom HDMI er koblet til).
5. Åpne **`http://midio.local`** (eller navnet du valgte) på mobilen, nettbrettet eller PC-en!

### Alternativ 2: Fra Mac (eller med Raspberry Pi Imager)

1. Skriv **Raspberry Pi OS Lite (64-bit)** til SD-kortet med **[Raspberry Pi Imager](https://www.raspberrypi.com/software/)**.
2. Åpne **Edit Settings** før skriving og fyll inn:
   - **Hostname:** `midio` (kan endres når som helst senere i innstillingene)
   - **Username:** `pi` + valgt passord
   - **Wireless LAN:** Wi-Fi-navn, passord og land (`NO`)
   - **Services:** Huk av for **Enable SSH**
3. Sett kortet i Pi-en, koble til strøm, vent et par minutter og kjør fra Midio-mappen i **Terminal**:
   ```bash
   tar --exclude="./build" --exclude="./node_modules" --exclude="./.git" -czf - . | ssh pi@midio.local "sudo mkdir -p /opt/midio && sudo tar -C /opt/midio -xzf - && sudo bash /opt/midio/deploy/pi/setup_pi.sh"
   ```
4. Åpne **`http://midio.local`** når installasjonen er ferdig.

> **Tips – få Midio som app på mobilen:** Åpne Midio i Safari (iPhone/iPad) eller Chrome (Android) og velg **«Legg til på Hjem-skjerm»**. Da åpnes Midio i fullskjerm som en vanlig app, og støtter nedlasting av lydbøker til offline-bruk.

---

## Bruksmanual

> **Innebygd Hjelp i appen:** Du finner også en komplett, søkbar **Hjelp & Bruksguide (`?`)** direkte inne i Midio (øverst på skjermen, i menyen `☰` og inne i *Innstillinger*) med direkte snarveier til alle funksjoner.

### 1. Utseende, temaer og egen startside

Midio kan se helt forskjellig ut på telefonen i lomma og på nettbrettet på kjøkkenveggen:

- **Bytt tema:** Trykk **`Tilpass Hjem`** øverst på startsiden (eller åpne **Innstillinger → Utseende & Startside**) for å velge mellom de 5 temaene: *Spatial Audio*, *Nordic Minimal*, *Vintage Hi-Fi Rack*, *Roon-stil* og *Bento Dashboard*.
- **Velg innhold på startsiden:** Bruk et ferdig hurtigvalg (*Rolig standard*, *Minimal radio*, *Kjøkken & Familie* eller *Hi-Fi-entusiast*), eller slå enkeltmoduler av og på i den rekkefølgen og bredden du ønsker.
- **Tilpass bunnmenyen:** Skjul faner du ikke bruker på den aktuelle skjermen. Fysiske kilder som CD, DVD, platespiller, DAB+ og nettverksdisk skjules automatisk når de ikke er tilkoblet, og dukker opp straks du plugger dem i.
- **Analoge VU-metere, frekvensspekter og sangtekster:** Åpne fullskjermsspilleren ved å trykke på sporet nederst, og trykk på albumcoveret for å veksle mellom **Cover**, **Analoge VU-metere**, **Frekvensspekter** og **Rullende sangtekst**.

---

### 2. Radio, NRK «Fra start», DAB+/FM og Podkast

- **Favoritter på forsiden:** Trykk på stjernen (`☆` / `★`) på en hvilken som helst radiokanal for å feste eller fjerne den fra *Husets favoritter*.
- **NRK direkteoversikt & «⟲ Fra start»:** På NRK-kanalene ser du direkte på kortet hvilket program som sendes nå og hvor langt det har kommet. Kom du sent inn i sendingen, trykker du bare **`⟲ Fra start`** for å høre hele programmet fra første sekund.
- **Flere land og tusenvis av kanaler:** Under **Innstillinger → Radio & Podkast** kan du bytte standard landpakke (beholder egne favoritter), søke fritt i over 30 000 radiokanaler fra hele verden eller legge inn egne strømmelenker.
- **DAB+ og FM uten internett (hytte & beredskap):** Plugger du inn en rimelig `RTL-SDR` USB-antennepinne, kan Midio motta vanlige DAB+- og FM-sendinger rett fra lufta helt uten nettilgang – og automatisk svitsje over til FM/DAB+ dersom internett skulle falle ut.
- **Podkaster:** I **Podkast**-fanen søker du samtidig i NRK Radio/Podkast og Apple Podcasts, eller limer inn en vanlig podkastlenke. Midio husker hvor langt du har kommet på tvers av rom.

---

### 3. Høyttalere, Multi-rom, Romkorreksjon og Intercom

- **Velg hvor lyden skal spilles:** Trykk **`Høyttalere`** nederst til høyre for å slå rom og høyttalere av eller på mens musikken spiller – kombiner fritt lokal forsterker/DAC, TV-lyd (HDMI), **AirPlay 2-høyttalere** og **Bluetooth-høyttalere**.
- **Lytt direkte på telefonen eller PC-en:** I samme meny kan du velge **Kun her** eller **Begge** under *Denne telefonen / PC-en* dersom du vil ta med deg lyden i øreproppene på verandaen.
- **Lagre Rom-scener:** Har du en fast kombinasjon av høyttalere (f.eks. *«Kjøkken + Stue»*), trykker du **`+ Lagre aktive rom`** for å lagre den som en hurtigknapp – og bruke den i vekkerklokker eller når du setter på en vinylplate.
- **Grupper flere Midio-bokser & «Følg meg»:** Har du flere Raspberry Pi-er med Midio i huset, trykker du **`Skann LAN`** i **Flåte-menyen** øverst for å finne dem automatisk (eller parer direkte med `navn.local / IP` + Admin-PIN, også over VLAN og WireGuard). Trykk **`🔗 Grupper alle bokser`** for å spille synkronisert i hele huset med felles gruppevolum, eller trykk **`Skann nærhet`** under **«Følg meg i huset»** for å la lyden følge telefonen eller smartklokken din fra rom til rom.
- **Akustisk romkalibrering på 12 sekunder (*TrueRoom*) & Subwoofer:**
  1. Åpne **`Lyd & Timer`** (over `https://`) og velg **`Studio-EQ, Romkorreksjon & 2.1 Delefilter`**.
  2. Velg utgangen du vil tilpasse, trykk **`Kalibrer rommet (12 sek)`** og hold mobilen der du pleier å sitte – Midio måler rommet og tilpasser lyden automatisk for akkurat den høyttaleren.
  3. Har du aktiv subwoofer på en egen utgang, kan du aktivere **2.1 Subwoofer-delefilter** med justerbar delefrekvens (`40–120 Hz`), nivå og fasevender (`0° / 180°`).
- **Hus-Intercom:** Send en talemelding fra forsiden eller veggpanelet (enten med egen stemme eller lest opp med innebygd norsk stemme). Musikken dempes mykt mens beskjeden spilles, og fortsetter automatisk etterpå.

---

### 4. Lydbøker – hjemme og offline på reise

- **Egne lytteprofiler:** I **Lydbok**-fanen kan hvert familiemedlem velge sitt eget navn øverst slik at bokmerker, fremdrift og hastighet (`0.75x – 2.0x`) holdes helt adskilt.
- **Smarte lydbokfunksjoner:** Etter en lengre pause spoler Midio automatisk noen sekunder tilbake så du raskt finner sammenhengen, og innsovningstimeren har eget valg for å stoppe **ved slutten av kapittelet**.
- **Ta med boken på flyet eller fjellet:** Åpne en lydbok på mobilen og velg **`Last ned for offline-bruk`**. Boken lagres på telefonen slik at du kan lytte helt uten dekning – når du kommer hjem på Wi-Fi igjen, oppdateres bokmerket automatisk.
- **Les inn fysiske lydbok-CD-er:** Har du lydbøker på CD (én eller flere plater), kan du sette dem i et USB CD-drev og la Midio samle alle platene til én ferdig, kapitteldelt lydbok i arkivet.

---

### 5. Musikkbibliotek, Vinyl, Kassett, CD og Nettverkslagring (NAS)

- **Spill trådløst fra mobilen:** Midio dukker opp som vanlig høyttaler i **AirPlay 2**, **Spotify Connect** og **Bluetooth** (åpne 2-minutters paring under *Innstillinger → Lyd & Bluetooth* første gang, så slipper du at naboer kobler seg på). Lyden videresendes automatisk til alle rom du har valgt i Midio.
- **Platespiller & Kassett:**
  - Koble en USB-platespiller eller et lite USB-lydkort til Pi-en. Så snart du legger stiften på vinylplaten, våkner Midio og spiller platen trådløst til valgte rom.
  - **Vinyl-ID** lytter på musikken og henter automatisk LP-cover, artist, låtnavn og sangtekst opp på skjermen.
  - Med **Vinyl/Kassett-Studio** kan du ta opp hele LP-sider eller gamle kassetter til musikkbiblioteket med automatisk oppdeling mellom låtene.
- **USB CD-spiller:** Sett en CD i et USB CD-drev – Midio henter albuminfo og cover automatisk. Spill platen direkte i hele huset, eller trykk **Ripp CD** for å lagre albumet i tapsfri kvalitet (og løse ut platen når den er ferdig).
- **Nettverkslagring (SMB / NFS) & Musikkservere:**
  - Under **Innstillinger → Lagring (SMB & NAS)** kan du koble til delte mapper på NAS eller server separat for **Musikk**, **Lydbøker** og **Filmer & Serier** – og styre hvor ofte Midio skal se etter nye filer.
  - Har du **Navidrome**, **Subsonic**, **Jellyfin** eller **Lyrion / Squeezelite**, kobles disse til på samme sted.

---

### 6. Film, Serier og USB DVD-kino

- **Ett samlet film- og seriebibliotek:** Under **TV → 🎬 Filmer & DVD** samles filmer og TV-serier fra lokal lagring og nettverksdisk, sortert med plakater, sesonger og *«Fortsett der du slapp»* per profil.
- **Se på TV-en eller direkte på mobilen/nettbrettet:**
  - Velg **Spill på TV** for fullskjerms kino på tilkoblet HDMI-TV. Trykk **`OK`** eller piltastene på TV-fjernkontrollen under filmen for å hente frem **Kino-HUD på skjermen** – der ser du tidslinje og gjenværende spilletid, spoler (`-30s` / `+30s`), justerer volum, bytter lydspor, undertekst eller kapittel, og kan slå på **Action / Nattkino** *(tydeligere dialog og jevnere lydeffekter)*. **`Tilbake`** lukker først kontrollinjen trygt uten å avbryte filmen.
  - Velg **Spill her i nettleseren** for å strømme filmen med undertekster direkte til telefonen, iPad-en eller laptopen i senga eller på kjøkkenet.
- **Fysisk DVD-spiller & lagring:** Setter du en DVD-film i USB-drevet, dukker den opp automatisk på Hjem- og TV-skjermen. Spill filmen direkte, eller kopier den med kapitler og lydspor rett inn i filmbiblioteket (lokalt eller på NAS).
- **Automatisk kinolys:** Har du koblet til smarthjem-lys, kan Midio dempe stua automatisk når filmen begynner og løfte lyset forsiktig når du setter på pause.

---

### 7. TV-visning med Fjernkontroll, Hvileskjerm, Veggpanel og Møterom

- **To valgfrie TV-visninger med fjernkontroll:** Når Midio er koblet i TV-en med HDMI, kan du under **TV → 🖥 TV-hvileskjerm** velge akkurat den opplevelsen du vil ha:
  - **Klassisk Hvileskjerm & Nå Spilles *(standard)*:** Rolig oversikt som bruker minimalt med strøm og minne, der **piltastene** på TV-fjernkontrollen henter frem en rask favoritt- og CD-stripe nederst på skjermen.
  - **Full Interaktiv Web-app på TV:** Viser **hele Midio-appen direkte på TV-skjermen** slik at du får tilgang til absolutt alle funksjoner (radio, NRK «Fra start», podkast, lydbøker, musikk, filmer/DVD, høyttalervalg, 10-bånds EQ, stemningslys og innstillinger) fra sofaen med TV-fjernkontrollen:
    - **Piltaster + `OK` + `Tilbake`:** Tydelig gyllen markeringsramme flytter seg mellom alle knapper, kort, menyer og spaker.
    - **Innebygd norsk skjermtastatur på TV-en:** Velger du et søkefelt eller PIN-felt med `OK`, åpnes et oversiktlig tastatur på skjermen slik at du kan søke med bare piltastene.
    - **Fargetaster som hurtigvalg:** **Rød** åpner fullskjerm *Spiller nå* / VU-meter, **Grønn** åpner *Høyttalere & Rom*, **Gul** åpner *Lyd, EQ & Stemning*, og **Blå** åpner *Hurtigsøk*. Starter du en film eller DVD, bytter TV-en automatisk til fullskjerms kino og går rett tilbake til appen når filmen stoppes.
- **Vær, kalender og bildekarusell på TV-en:** Under **TV → 🖥 TV-hvileskjerm** kan du slå på:
  - **Været fra Yr:** Søk fritt etter alle norske byer, bygder, øyer og fjell (Namsos er forhåndsvalgt).
  - **Kalender:** Lim inn en privat `.ics`-kalenderlenke for å vise avtaler eller møteromsstatus (*LEDIG / OPPTATT NÅ*).
  - **Fotokarusell:** Last opp bilder fra mobilen, eller stikk inn en USB-minnepenn med en mappe kalt **`MidioPhotos`** for øyeblikkelig bildevisning i full HD.
- **Veggpanel (`/panel`) & Fest-Jukebox (`/jukebox`):**
  - Åpne **`https://midio.local/panel`** på en veggmontert iPad eller berøringsskjerm for en ryddig oversikt med stort ur, vær, favorittknapper, Intercom og automatisk nattdemping.
  - Slå på **Fest-Jukebox** når du har besøk – gjestene skanner QR-koden på TV-en, legger inn låtønsker og stemmer frem neste sang uten å avbryte det som spilles nå.
- **Trådløs skjermdeling & Møteromsmodus (`/cast`):**
  - Bytt mellom **Hjemmemodus** (åpen deling) og **Møteromsmodus** (4-sifret PIN-kode på TV-skjermen).
  - Del skjerm og lyd fra **Mac/iPhone/iPad** (Skjermdublering / AirPlay), **Windows & Linux** (`Win + K` trådløs skjerm) eller direkte fra enhver nettleser på **`https://midio.local/cast`** (med *Frys bilde*-knapp).
  - Med en ekstra USB Wi-Fi-pinne kan Midio i tillegg sette opp et eget **5 GHz gjeste-/møteroms-Wi-Fi** med QR-kode på TV-en, ferdig adskilt fra resten av privat-/bedriftsnettet.

---

### 8. Smarthjem, Levende Musikklys og Vekkerklokke

- **Musikklys og romstemninger:** Koble til **Home Assistant**, **Philips Hue**, **Twinkly** eller **WLED** under **Innstillinger → Smarthjem**. Med stemningsknappen øverst kan du velge rolige lysscener (*Peiskos*, *Regnværsro*, *Vinyl Lounge*), sette på innebygde **Nordiske Lydlandskap** (peis, regn, skog), eller la lysene pulsere i takt med musikken.
- **Home Assistant & Apple HomeKit:** Midio kan sende alle kontroller, kanaler og TV-fjernkontrolltrykk rett inn i Home Assistant (via MQTT under *Innstillinger → Smarthjem*), og viser ferdig paringskode for **Apple Hjem-appen** under *Innstillinger → Lyd & Bluetooth*.
- **Vekkerklokke med myk oppstart:** Sett opp ukedagsalarmer med valgfri radiokanal, rom-scene og myk volumøkning (*fade-in*). Skulle nettet være borte om morgenen, vekker Midio deg trygt med en innebygd lokal vekketone.

---

## WireGuard VPN & Gateway for andre enheter

Midio kan fungere både som **WireGuard VPN-klient** og som **VPN-Gateway** for andre enheter på lokalnettet ditt – helt uten at du trenger å installere VPN-apper på TV-bokser eller gjesteenheter.

### Slik setter du det opp

1. Åpne **Innstillinger → Sikkerhet & VPN** og gå til **WireGuard VPN-klient & LAN-Gateway**.
2. **Last inn konfigurasjon:** Trykk **`Velg ferdig .conf-fil`** (eller lim inn teksten fra `.conf`-filen), gi profilen et navn og trykk **`Last inn WireGuard-konfigurasjon`**.
   - Midio viser umiddelbart tilkoblingsstatus, tunnel-adresse, endepunkt, siste handshake og datatrafikk.

### Del VPN-forbindelsen med andre enheter på nettet (Gateway)

Vil du at f.eks. en **Apple TV**, **Smart-TV**, **PC/Mac** eller **mobil** på samme nett skal bruke WireGuard-forbindelsen?

1. Huk av for **`Aktiver LAN-Gateway`** og velg ønsket rutingmodus:
   - **Hele boksen + Gateway:** Både Midio selv og enheter som bruker Midio som Gateway går gjennom VPN-tunnelen *(praktisk f.eks. i utlandet mot norsk VPN hjemme, slik at både Midios egen radio og Apple TV får norsk tilkobling)*.
   - **Kun Gateway for andre enheter:** Midios egen radio- og musikkavspilling går som normalt direkte på lokalnettet, mens kun enheter som peker til Midio som Gateway sendes gjennom VPN-tunnelen.
2. Trykk **`Lagre ruting & Gateway`**. Det grønne veiledningskortet viser nå Midios lokale IP-adresse.
3. På enheten som skal bruke VPN-forbindelsen åpner du nettverksinnstillingene, bytter IP-oppsett fra Automatisk (DHCP) til **Manuelt**, beholder en ledig IP-adresse på lokalnettet, og setter:
   - **Ruter / Standard Gateway:** Midios lokale IP-adresse *(vises i kortet)*
   - **DNS-server:** Midios lokale IP-adresse *(vises i kortet)*

> **Innebygd sikkerhetsnett (Kill-Switch):** Når Kill-Switch står på (standard), passer Midio på at enheter som bruker Midio som VPN-Gateway aldri lekker ukryptert trafikk ut på vanlig internett dersom VPN-forbindelsen skulle miste kontakten.

---

## USB over Ethernet – del og bruk USB-utstyr på tvers av rom

Har du for eksempel et USB CD/DVD-drev i bokhylla, en DAB+-antenne ved vinduet på loftet eller en platespiller i et annet rom? Med **USB over Ethernet** kan én Midio-boks dele fysiske USB-enheter over nettverket, og en annen Midio-boks (eller PC/server) kan koble dem til som om kabelen stod rett i boksen.

1. Åpne **Innstillinger → Utstyr, CD & TV** og finn **USB over Ethernet**.
2. **Del USB-utstyr fra en boks (Tjener):**
   - Trykk **`Del på nettet`** ved USB-enheten du vil gjøre tilgjengelig. Systemdisk og aktiv nettverksforbindelse er automatisk beskyttet så du aldri kan koble ut noe boksen trenger for å kjøre.
   - Under **Tilgangskontroll** er delingen som standard låst til **kun privat lokalnett og WireGuard**, og du kan i tillegg begrense tilgangen til en egen **IP-hviteliste**.
3. **Koble til USB-utstyr på en annen boks – eller del med hele flåten:**
   - Trykk **`Søk i Midio-flåten`** for å finne delte USB-enheter fra andre Midio-bokser i huset automatisk, eller søk direkte på IP-adresse/vertsnavn (fungerer også over WireGuard mellom hjem og hytte).
   - Trykk **`Koble til`** – enheten dukker opp direkte i Midio med **automatisk gjenoppkobling** etter omstart eller nettverksbrudd.
   - Huker du av **`Del i flåte`**, registreres USB-enheten automatisk som klar på alle sammenkoblede Midio-bokser i huset. Da kan du bytte hvilket rom som bruker USB-utstyret med ett klikk på **`Koble til her`** *(forrige boks frigjør automatisk enheten i bakgrunnen)*.

---

## Innebygd NFS NAS – del lokal lagring og USB-disker på nettverket

Hver Midio-enhet kan også fungere som din egen **NAS (nettverkslagring) over NFS**, slik at du kan dele både enhetens egen lagringsplass og tilkoblede USB-minnepenner eller USB-harddisker med andre Midio-bokser i huset, Mac, Linux, mediespillere på TV-en eller over **WireGuard VPN**.

1. Åpne **Innstillinger → Lagring (SMB & NAS)** og utvid **Del denne enheten som NAS over NFS**.
2. **Del lokale mapper:**
   - Slå på deling enkeltvis for **Felles NAS-lagring** *(egen fellesmappe for valgfrie filer og sikkerhetskopier)*, **Filmer & Serier**, **Musikk**, **Lydbøker** eller **Bilder**.
   - Velg per mappe om andre enheter skal ha **Kun lesing (`ro`)** eller **Les og skriv (`rw`)**.
3. **Del tilkoblede USB-harddisker og minnepenner:**
   - Koble til en USB-disk eller minnepenn *(støtter vanlige formater fra både Windows, Mac og Linux, og fungerer også for USB-disker tilkoblet via USB over Ethernet)*.
   - Når automatisk USB-deling står på, monteres og deles disken automatisk så snart den kobles til. Før du tar ut disken fysisk, trykker du **`Løs ut trygt`** i oversikten.
4. **Koble til på sekundær boks eller datamaskin:**
   - **Fra en annen Midio-boks:** Trykk **`Søk i Midio-flåten`** under *Lagring (SMB & NAS)* og koble mappen rett inn som Musikk-, Lydbok- eller Filmbibliotek med **ett klikk**.
   - **Fra Mac, Linux eller TV-apper:** Trykk **`Kopier sti`** ved mappen (f.eks. `midio.local:/nfs/filmer` eller `midio.local:/nfs/usb/minnepenn`).
   - Tilgangen er som standard beskyttet med brannmur til **kun privat lokalnett og WireGuard** *(eller egen IP-hviteliste)*, og systemdisken er alltid beskyttet.

---

### Sikkerhet, Backup, Enhetsnavn og Oppdatering

- **Bytt nettverksnavn (`.local`):** Under **Innstillinger → System & Backup** kan du gi boksen nytt visningsnavn og adresse (f.eks. fra `midio.local` til `stue.local` eller `hytte.local`) med ett klikk.
- **«Del i flåte» med automatisk biblioteksoppkobling:** Har du flere Midio-enheter sammenkoblet i huset, kan du huke av **`Del i flåte`** direkte på NAS-mapper (Musikk, Lydbøker, Filmer & Serier, Medieserver), innebygd NFS-deling og **USB over Ethernet**-utstyr. Da sendes konfigurasjonen kryptert til alle sammenkoblede bokser, nettverksdiskene monteres automatisk, og film-, lydbok- og musikkbibliotekene dukker opp uten at du må sette opp noe på nytt. Kobler du sammen en ny Midio-boks senere, synkroniseres aktive flåtedelinger automatisk begge veier.
- **Sikkerhetskopi & Flåte-kloning:** Last ned hele oppsettet som én fil, eller synkroniser kanaler, podkaster, lydbokprofiler, EQ, vekkerklokker, NAS-oppsett og USB over Ethernet-enheter direkte til **hele Midio-flåten** (eller én valgt boks) under **Innstillinger → System & Backup**.
- **Selvhelbredende app for fast åpen iPad og veggpanel:** Står en iPad eller skjerm fast åpen på kjøkkenbenken eller veggen (`/panel`), håndterer appen midlertidige Wi-Fi-brudd og omstarter helt på egen hånd – den fjerner selv feilmeldinger og laster inn åpne visninger på nytt så snart kontakten er tilbake, uten å hoppe ut av hjemskjermen.
- **Admin-PIN, Gjestelås & Ekte HTTPS:** Under **Innstillinger → Sikkerhet & VPN** velger du egen Admin-PIN, kan låse hovedsiden på bedriftsnett med egen tilgangskode, og hente gratis, gyldig HTTPS-sertifikat (Let's Encrypt) for eget domene (f.eks. via Domeneshop eller Cloudflare) helt uten å åpne porter i ruteren.
- **Ett-klikks og nattlig systemoppdatering med automatisk opprydding:** Oppgrader manuelt eller slå på nattlig auto-oppdatering (kjører kun når ingenting spilles og ingen alarm ringer den neste timen) under **Innstillinger → System & Backup** – med automatisk tilbakerulling ved feil og automatisk sletting av gamle midlertidige byggefiler slik at lagringsplassen aldri fylles opp.

---

## Hvilken Raspberry Pi passer?

Midio tilpasser seg modellen din automatisk ved oppstart:

| Modell | Wi-Fi | Hva den passer til |
| :--- | :--- | :--- |
| **Raspberry Pi 4 eller 5** *(2–8 GB)* | 2,4 og 5 GHz | **Anbefalt til alt** – full pakke med 1080p film/DVD på TV, videostrømming til mobil, bildekarusell, trådløs skjermdeling, rask WireGuard-Gateway, norsk tale-Intercom og multi-rom. |
| **Raspberry Pi 3 Model B+** *(1 GB)* | 2,4 og 5 GHz | Ypperlig til all musikk, radio, podkast, lydbøker, romkorreksjon/EQ, multi-rom, WireGuard og 720p TV-visning. |
| **Raspberry Pi 3 Model B & Zero 2 W** | Kun 2,4 GHz | Ypperlig som kompakt lyd-, radio-, lydbok- og multi-romsspiller. |

**Støttede lydutganger:** Lydkort på toppen av Pi-en (I2S Hi-Fi DAC HAT som HiFiBerry, IQaudio og Allo), USB-DAC/forsterker, HDMI til TV/lydplanke/receiver, 3,5 mm minijack, AirPlay 2 og trådløse Bluetooth-høyttalere.

---

## Test Midio på PC eller Mac

Har du **[Docker](https://www.docker.com/)** på maskinen din, kan du prøve hele Midio-grensesnittet – inkludert ekte radio- og podkastlytting, temaer, lydbøker og simulator for multi-rom og WireGuard – på under ett minutt:

```bash
docker compose -f docker-compose.dev.yml up -d --build
```

1. Åpne **`http://127.0.0.1:8080`** i nettleseren.
2. Trykk **`Høyttalere`** nederst til høyre og velg **`Kun her`** under *Denne telefonen / PC-en* for å høre lyden direkte på maskinen.
3. Standard Admin-PIN i testmodus er **`1234`**. Stopp igjen med `docker compose -f docker-compose.dev.yml down`.

---

## Personvern og trygghet

- **100 % ditt eget system:** Ingen skykontoer, ingen sporing og ingen avhengighet av eksterne nettsider for at brukergrensesnittet skal fungere.
- **Fungerer også når nettet er nede:** Lokale musikkfiler, lydbøker, CD, DVD, platespiller, DAB+/FM-antenne, lydlandskap og vekkerklokke fungerer helt uavhengig av internett.
- **Bygget med sikkerhet fra bunnen av:** Krypterte lagrede nøkler, automatisk sperre mot gjetting av PIN-koder, streng isolasjon på gjeste-Wi-Fi og sikker håndtering av opplastede VPN-profiler.
