#!/bin/bash
# Collega le notifiche del campanello all'app Home Assistant dell'iPhone.
# Chiede l'indirizzo di Home Assistant e un codice di accesso (non viene mostrato),
# trova da solo il telefono e salva tutto nel file .env del server.
cd "$(dirname "$0")/.." || exit 1

read -r -p "Indirizzo di Home Assistant [http://homeassistant.local:8123]: " HA_URL
HA_URL=${HA_URL:-http://homeassistant.local:8123}
case "$HA_URL" in http*) ;; *) HA_URL="http://$HA_URL" ;; esac
HA_URL=${HA_URL%/}
case "$HA_URL" in *:[0-9]*) ;; *) HA_URL="$HA_URL:8123" ;; esac

read -r -s -p "Incolla il codice di accesso di Home Assistant (non si vede) e premi Invio: " HA_TOKEN
echo
if [ -z "$HA_TOKEN" ]; then echo "CODICE-MANCANTE"; exit 1; fi

SERVICES=$(curl -s -m 15 -H "Authorization: Bearer $HA_TOKEN" "$HA_URL/api/services")
if ! echo "$SERVICES" | grep -q '"domain"'; then
  echo "HOME-ASSISTANT-NON-RISPONDE: controlla indirizzo e codice"; exit 1
fi
PHONES=$(echo "$SERVICES" | grep -o '"mobile_app_[a-z0-9_]*"' | tr -d '"' | sort -u)
if [ -z "$PHONES" ]; then
  echo "NESSUN-TELEFONO: apri l'app Home Assistant sull'iPhone e accedi, poi riprova"; exit 1
fi
echo "Telefoni trovati:"; echo "$PHONES" | nl
COUNT=$(echo "$PHONES" | wc -l)
if [ "$COUNT" -gt 1 ]; then
  read -r -p "Numero del tuo iPhone: " N
  HA_NOTIFY=$(echo "$PHONES" | sed -n "${N:-1}p")
else
  HA_NOTIFY=$PHONES
fi

touch .env
sed -i '/^HA_URL=/d;/^HA_TOKEN=/d;/^HA_NOTIFY=/d' .env
printf 'HA_URL=%s\nHA_TOKEN=%s\nHA_NOTIFY=%s\n' "$HA_URL" "$HA_TOKEN" "$HA_NOTIFY" >> .env
chmod 600 .env
echo "Salvato: notifiche su $HA_NOTIFY"
docker compose up -d --force-recreate posters netatmo >/dev/null 2>&1
sleep 6
curl -s -X POST http://127.0.0.1:8094/notify/test; echo
echo "=== FATTO ==="
