# --- Steg 1: Kompiler 100 % lokal Tailwind CSS (ingen CDN i runtime, lavminne-sikret for RPi 3 1 GB) ---
FROM node:20-alpine AS ui-builder
ENV NODE_OPTIONS="--max-old-space-size=384"
WORKDIR /build

COPY package.json tailwind.config.js ./
RUN npm install --no-audit --no-fund

COPY app/templates ./app/templates
COPY app/static/booting.html ./app/static/booting.html
COPY app/static/js ./app/static/js
COPY app/static/src ./app/static/src
RUN npm run build:css


# --- Steg 2: Herdet Python runtime med dedikert non-root bruker ---
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --gid 10001 midio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin midio \
    && mkdir -p /app /app/tls-default /var/lib/midio/logos /var/lib/midio/audiobooks /var/lib/midio/audiobooks-nas /var/lib/midio/movies /var/lib/midio/movies-nas /var/lib/midio/movie-posters /run/midio /srv/midio/static /srv/midio/tls \
    && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
       -keyout /app/tls-default/midio.key -out /app/tls-default/midio.crt \
       -subj "/CN=midio.local" \
       -addext "subjectAltName=DNS:midio.local,DNS:midio3.local,DNS:localhost,IP:127.0.0.1" \
    && chmod 644 /app/tls-default/midio.crt /app/tls-default/midio.key \
    && chown -R midio:midio /app /var/lib/midio /run/midio /srv/midio

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=midio:midio app ./app
COPY --chown=midio:midio hostd ./hostd
COPY --chown=midio:midio migrations ./migrations
COPY --chown=midio:midio wsgi.py ./
COPY --from=ui-builder --chown=midio:midio /build/app/static/css/main.css ./app/static/css/main.css

# Generer lokale SVG-kanallogoer, PWA-ikon og fallback-vekketone under build
RUN python3 hostd/assets/generate_fallback_wav.py \
    && python3 migrations/seed_norwegian_radio.py \
    && chown -R midio:midio /app/app/static/logos /app/app/static/icons /app/hostd/assets

USER midio

EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=10s --start-period=25s --retries=4 \
    CMD /bin/bash -c "exec 3<>/dev/tcp/127.0.0.1/8000 && printf 'GET /healthz HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n' >&3 && head -n 1 <&3 | grep -q '200'"

CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "16", "--timeout", "180", "wsgi:app"]
