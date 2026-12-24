# Running it on a server

Install and configuration are in the [README](../README.md). This is the part around it.

## One Windows machine

Simplest: server and MT5 on the same Windows VPS. Autostart the server with Task Scheduler or NSSM,
start in the project folder:

    python -m signalbridge serve --log signalbridge.log

Keep the clock synced, late alerts are judged by it.

## Linux server, MT5 somewhere else

    sudo useradd --system --no-create-home --shell /usr/sbin/nologin signalbridge
    sudo git clone https://github.com/humer90000/signal-bridge /opt/signalbridge
    sudo mkdir -p /etc/signalbridge /var/lib/signalbridge
    sudo cp /opt/signalbridge/config/config.example.json /etc/signalbridge/config.json
    sudo nano /etc/signalbridge/config.json     # secrets, "database": "/var/lib/signalbridge/signalbridge.db"
    sudo chown -R root:signalbridge /etc/signalbridge
    sudo chmod 640 /etc/signalbridge/config.json
    sudo chown signalbridge: /var/lib/signalbridge

The news file is looked up next to the config. Copy your calendar there or set `"file": ""`.

`/etc/systemd/system/signalbridge.service`:

    [Unit]
    Description=SignalBridge
    After=network-online.target
    Wants=network-online.target

    [Service]
    User=signalbridge
    WorkingDirectory=/opt/signalbridge
    ExecStart=/usr/bin/python3 -m signalbridge serve -c /etc/signalbridge/config.json
    Restart=always
    RestartSec=2
    NoNewPrivileges=yes
    ProtectSystem=strict
    ProtectHome=yes
    PrivateTmp=yes
    ReadWritePaths=/var/lib/signalbridge

    [Install]
    WantedBy=multi-user.target

Then:

    sudo systemctl daemon-reload
    sudo systemctl enable --now signalbridge
    journalctl -u signalbridge -f

## HTTPS

Caddy:

    bot.example.com {
        handle /webhook { reverse_proxy 127.0.0.1:8080 }
        handle /health { reverse_proxy 127.0.0.1:8080 }
        handle /api/v1/sync { reverse_proxy 127.0.0.1:8080 }    # only if MT5 is on another machine
        respond 404
    }

nginx, with a certificate you already have:

    server {
        listen 443 ssl;
        server_name bot.example.com;
        ssl_certificate     /path/to/fullchain.pem;
        ssl_certificate_key /path/to/privkey.pem;
        client_max_body_size 1m;

        location = /webhook     { proxy_pass http://127.0.0.1:8080; }
        location = /health      { proxy_pass http://127.0.0.1:8080; }
        location = /api/v1/sync { proxy_pass http://127.0.0.1:8080; }
        location /              { return 404; }
    }

The server has no cap on stalled connections, so add rate limiting in the proxy if the address is
public. Check from outside: `https://bot.example.com/health` gives 503 until an EA is connected,
200 after.

The status page stays private. From your own computer:

    ssh -L 8080:127.0.0.1:8080 user@your.server

and open http://127.0.0.1:8080.

## Update and backup

    sudo git -C /opt/signalbridge pull
    sudo systemctl restart signalbridge

Back up `config.json` and the database. The EA keeps its own journal in the terminal's `MQL5/Files`,
don't delete it while orders are open.

## Before going live

- [ ] EA compiles, status page shows no `block`
- [ ] demo order has the right size, SL and TP (check the money at risk by hand for your symbol)
- [ ] pull the network, restart server and terminal: nothing doubled
- [ ] "close all" works, notifications arrive, something watches `/health`
- [ ] check what your indicator really sends and whether it repaints
- [ ] a few weeks on demo, then minimum lot
