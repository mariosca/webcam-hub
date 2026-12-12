# Webcam Hub

Una sola app sull'iPhone per vedere in diretta le telecamere di casa, di marche diverse, in una griglia.
Prototipo che gira su una VM del server Proxmox di casa e si apre dal telefono tramite Tailscale.

Cosa c'e' oggi:
- la griglia per iPhone (1, 2 o 3 riquadri per riga, tocco per ingrandire, audio a richiesta);
- il collegamento alle telecamere che offrono un flusso video locale (Ezviz, ISIWI, alcune Eufy);
- una telecamera "Prova" con un video finto, per controllare che tutto funzioni.

Prossimi passi: Netatmo, Eufy senza RTSP, Blink, Psync (vedi il piano nel progetto).

## 1. Creare la VM su Proxmox

1. Scarica l'immagine di **Debian** (versione attuale, file `netinst`) dentro Proxmox: *local > ISO Images > Download from URL*.
2. *Create VM*: 2 CPU, 2 GB di RAM, 16 GB di disco, rete sul bridge di casa (di solito `vmbr0`).
3. Installa Debian senza ambiente grafico, con il server SSH.

## 2. Preparare la VM (una volta sola)

Collegati alla VM e lancia:

```bash
# Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # poi esci e rientra

# Tailscale (la VM entra nella tua rete Tailscale)
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

## 3. Installare Webcam Hub

```bash
git clone https://github.com/mariosca/webcam-hub.git
cd webcam-hub
cp .env.example .env
nano .env                  # scrivi qui le password delle telecamere
nano config/go2rtc.yaml    # togli il # davanti alle tue telecamere e metti gli indirizzi giusti
docker compose up -d
```

Le password stanno solo nel file `.env` sulla VM: non vengono mai caricate su GitHub.

## 4. Aprirla sull'iPhone

1. Sull'iPhone accendi Tailscale.
2. In Safari apri `http://<nome-della-VM>:1984` (il nome lo trovi nell'app Tailscale).
3. Tocca *Condividi > Aggiungi alla schermata Home*. Da li' si apre come un'app.

## Aggiungere una telecamera

Nel file `config/go2rtc.yaml`, sotto `streams:`, ogni telecamera ha un nome e un indirizzo.
Se aggiungi anche `nome_hd`, la griglia usa la versione leggera e l'ingrandimento quella in piena qualita'.
Dopo ogni modifica: `docker compose restart`.

Per controllare che una telecamera risponda: `http://<nome-della-VM>:1984/api/streams` elenca le telecamere configurate.

## Telecamere aggiunte solo sul server (Tapo e altre RTSP)

Per non mescolarle con i file di GitHub, le telecamere di casa si scrivono in `config/local.yaml`
(esempio in `config/local.yaml.example`), con le password nel file `.env`. Poi `docker compose restart go2rtc`.

**Tapo**: nell'app Tapo, *Impostazioni della telecamera > Impostazioni avanzate > Account della telecamera*,
crea utente e password (solo lettere e numeri). Indirizzi: `rtsp://UTENTE:PASSWORD@IP:554/stream1`
(piena qualita') e `.../stream2` (leggera). I modelli Tapo a batteria non hanno RTSP.

## Netatmo

1. Su [dev.netatmo.com](https://dev.netatmo.com) crea un'app (*My apps > Create*).
2. Nella pagina dell'app, *Token generator*: spunta i permessi delle telecamere
   (`read_camera`, `access_camera`, `read_presence`, `access_presence`, `read_doorbell`, `access_doorbell`)
   e genera il token.
3. Scrivi nel file `.env`: `NETATMO_CLIENT_ID`, `NETATMO_CLIENT_SECRET` e il **refresh token**.
4. `docker compose up -d`. Le telecamere compaiono nella griglia come `Netatmo_<nome>`.

Il ponte (`bridge/netatmo_bridge.py`) rinnova da solo il collegamento e il link della diretta.
Il videocitofono Netatmo non offre la diretta tramite l'API: per lui il ponte mostra una foto aggiornata
ogni secondo circa (le telecamere Welcome e Presence invece vanno in diretta vera).
Per vedere cosa sta facendo: `docker logs webcam-hub-netatmo`.

## Eufy (telecamere senza RTSP, per esempio SoloCam C20)

1. Crea un **secondo account Eufy** e, dal tuo account principale, condividigli la HomeBase con i permessi
   di amministratore (l'invito viene accettato da solo). Usare il tuo account principale ti scollegherebbe dall'app.
2. Scrivi nel file `.env`: `EUFY_USERNAME`, `EUFY_PASSWORD` (del secondo account) ed `EUFY_COUNTRY`.
3. `docker compose --profile eufy up -d`. Le telecamere compaiono come `Eufy_<nome>`.
4. Se Eufy manda un codice di verifica per email:
   `docker compose exec eufy python3 /bridge/eufy_code.py 123456`

Nella griglia le Eufy mostrano l'ultima foto: la diretta parte solo quando tocchi il riquadro e si ferma pochi secondi dopo che chiudi, per la batteria.
Per vedere cosa succede: `docker logs webcam-hub-eufy-ws` e `docker logs webcam-hub-eufy`.

## Blink

1. Prepara l'immagine e fai il primo accesso (chiede il codice che Blink manda per SMS o email):
   ```
   docker compose --profile blink build blink
   docker compose --profile blink run --rm blink python3 /bridge/blink_login.py
   ```
2. `docker compose --profile blink up -d blink`. Le telecamere compaiono come `Blink_<nome>`.

Nella griglia si vede l'ultima foto salvata da Blink; la diretta parte solo quando tocchi il riquadro.
Il collegamento resta salvato in `data/blink/blink.json` (solo sul server).

## Come funziona

- **go2rtc** riceve i video delle telecamere e li manda al browser in WebRTC (ritardo minimo);
  se WebRTC non va, la griglia passa da sola a HLS, che Safari riproduce sempre.
- La web app e' nella cartella `web/`: HTML, CSS e JavaScript semplici, senza strumenti di compilazione.
- Quando l'app va in secondo piano i video si chiudono, per risparmiare batteria e banda.

## Registrazioni e archivio

Nella vista ingrandita di una telecamera c'è il pulsante **Registra**: il filmato (audio e video)
si salva sul server in `data/recordings/<giorno>/`. La registrazione continua anche se chiudi l'app
e si ferma da sola dopo un'ora. Il pulsante **Archivio** in alto mostra i filmati divisi per giorno,
da guardare, scaricare o eliminare.

Limiti (in `docker-compose.yml`, servizio `recorder`): al massimo 5 GB di filmati e 30 giorni;
oltre, i filmati più vecchi si cancellano da soli.

## Registrazioni automatiche (auto e persone)

Il servizio `auto` guarda alcune telecamere in certi orari e, se vede un'auto o una persona
nuova o in movimento, registra qualche secondo nell'Archivio (etichetta "Auto" o "Persona").
Nessuna notifica. Le regole sono in `docker-compose.yml`, voce `AUTO_RULES`:

    netatmo:auto:0-6:30, giardino:persona:22-6:60, fucci:persona:1-6:30

cioe' campanello Netatmo: auto dalle 00 alle 06, 30 secondi; Tapo Giardino: persone dalle 22 alle 06, 1 minuto.
