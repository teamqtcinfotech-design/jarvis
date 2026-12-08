// PM2 processes for JARVIS ONLY. Every name starts with "jarvis-" so nothing clashes with other apps on this server.
// Start/reload only through this file:  pm2 reload /srv/jarvis/deploy/ecosystem.config.js --update-env
// Never run "pm2 delete all", "pm2 kill" or "pm2 restart all" on a shared server.
const APP = '/srv/jarvis/backend';
const PORT = process.env.JARVIS_PORT || '8010';
const WALKIE_PORT = process.env.JARVIS_WALKIE_PORT || '8011'; // the walkie-talkie relay; nginx passes /ws/ to it
const LIVE11_PORT = process.env.JARVIS_LIVE11_PORT || '8012'; // the GPT-Live voice relay (core/live11.py); nginx passes /live to it

module.exports = {
  apps: [
    {
      name: 'jarvis-api',
      cwd: APP,
      script: `${APP}/.venv/bin/gunicorn`,
      // One worker process with threads (3 Dec 2026), not three processes: the act brain keeps per-process state that
      // every request of a phone must see (the sentence being read, its cancel, the dedupe of a repeated sentence, the
      // evidence warmed while he talks, the one-turn-at-a-time lock); split over three processes, the same sentence
      // could run twice and a cancel could miss. Eight threads carry the few phones; a brain turn waits on OpenAI, not
      // on the CPU.
      args: `jarvis.wsgi:application --bind 127.0.0.1:${PORT} --workers 1 --threads 8 --worker-class gthread --timeout 90 --access-logfile - --error-logfile -`,
      interpreter: 'none',
      uid: 'jarvis', // runs as an unprivileged user, not root
      gid: 'jarvis',
      env: { DJANGO_SETTINGS_MODULE: 'jarvis.settings', PYTHONUNBUFFERED: '1' },
      max_restarts: 10,
      restart_delay: 3000,
    },
    {
      name: 'jarvis-worker',
      cwd: APP,
      script: `${APP}/.venv/bin/python`,
      args: 'manage.py taskpanel_worker',
      interpreter: 'none',
      uid: 'jarvis',
      gid: 'jarvis',
      env: { DJANGO_SETTINGS_MODULE: 'jarvis.settings', PYTHONUNBUFFERED: '1' },
      max_restarts: 10,
      restart_delay: 5000,
    },
    {
      // The walkie-talkie relay: one open line per phone, one speaker at a time (core/walkie.py).
      name: 'jarvis-walkie',
      cwd: APP,
      script: `${APP}/.venv/bin/python`,
      args: `manage.py walkie_server --port ${WALKIE_PORT}`,
      interpreter: 'none',
      uid: 'jarvis',
      gid: 'jarvis',
      env: { DJANGO_SETTINGS_MODULE: 'jarvis.settings', PYTHONUNBUFFERED: '1' },
      max_restarts: 10,
      restart_delay: 3000,
    },
    {
      // The GPT-Live voice relay (30 Nov 2026): phones keep one WebSocket here, the relay holds the OpenAI session
      // (core/live11.py). Phones use it only when .env says JARVIS_LIVE_LINE=live11 and JARVIS_LIVE11_URL points at nginx's /live.
      name: 'jarvis-live11',
      cwd: APP,
      script: `${APP}/.venv/bin/python`,
      args: `manage.py live11_server --port ${LIVE11_PORT}`,
      interpreter: 'none',
      uid: 'jarvis',
      gid: 'jarvis',
      env: { DJANGO_SETTINGS_MODULE: 'jarvis.settings', PYTHONUNBUFFERED: '1' },
      max_restarts: 10,
      restart_delay: 3000,
    },
  ],
};
