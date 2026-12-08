# The local brain on the VPS (8 Dec 2026)

JARVIS's brain can think on a model that runs on the server itself, through Ollama, instead of GPT. The phones still
hear with their own Google recogniser and GPT still speaks the reply; only the thinking moves. Nothing of the
conversation leaves the box, and nothing is billed for it.

The server also runs other projects. The model lives in a fenced area the kernel enforces: it can never take more
than 2 of the 4 cores, never more than 5 GB of memory, never any swap, and if the whole box ever runs short of memory
the model is killed first. After three crashes in ten minutes it stays off until started by hand.

## What is on the server

| Piece | Where | Notes |
|---|---|---|
| User and folder | `ai`, `/srv/ai` (models in `/srv/ai/models`) | no shell, owns nothing else |
| The fence | `/etc/systemd/system/ai.slice` | CPUQuota 200%, CPUWeight 20, MemoryHigh 4500M, MemoryMax 5G, MemorySwapMax 0, IOWeight 20 |
| The service | `/etc/systemd/system/ollama.service` | runs as `ai` inside the slice, Nice 15, OOMScoreAdjust 1000, listens on 127.0.0.1:11434 only, `ProtectSystem=strict`, stays off after 3 crashes in 600 s |
| The program | `/usr/bin/ollama`, `/usr/lib/ollama` | official manual install (`ollama-linux-amd64.tar.zst`), 0.40.21 |
| The model | `qwen3.5:4b` (3.3 GB) and its copy `jarvis-brain` | `/srv/ai/Modelfile`: `num_thread 2`, `num_ctx 4096` (the brain asks for its own window per call) |
| Swap | `/swapfile`, 4 GB, swappiness 10 | a net for the OTHER processes; the model may not touch it |

Measured on 8 Dec 2026, two cores, thinking off: about 43 prompt tokens read a second, 13–16 words written a second,
6 s to load the model from disk (once; it then stays in memory for a day). A 1,000-token prompt took 24 s before the
first word. The brain therefore sends this model its compact prompt (`JARVIS_AI_COMPACT`, core/act.py): about 5,000
tokens of prompt and tools, read once per day while the model stays loaded, plus the turn's own words.

## Switch the brain to it

In `/srv/jarvis/backend/.env`:

```
JARVIS_AI_PROVIDER=ollama
JARVIS_LIVE_VOICE=false
```

Then `pm2 reload jarvis-api jarvis-worker`. The first `/health/` call shows `brain: local · on (jarvis-brain at
http://127.0.0.1:11434) · no call yet`; after a turn it shows the last call's reading and writing time.

`JARVIS_LIVE_VOICE=false` tells the phones there is no live line: they hear with their own recogniser and send text,
which is the design this model is for. GPT keeps speaking the replies (`JARVIS_VOICE_PROVIDER` stays openai).

Optional lines, with their defaults: `OLLAMA_BASE_URL=http://127.0.0.1:11434`, `OLLAMA_MODEL=jarvis-brain`,
`OLLAMA_NUM_CTX=8192`, `OLLAMA_KEEP_ALIVE=24h`, `OLLAMA_TIMEOUT_SECONDS=150`, `JARVIS_AI_EVIDENCE_CHARS=2500`.

## The warm-up (the first real test, 8 Dec 2026)

The brain's prefix (the compact prompt, the MD's memory block, the tools) is about 5,000 tokens: read cold it takes about
three minutes, longer than every timeout, and the first test ended in "samajh nahi aaya" on every sentence: each turn
timed out just short of finishing, the next sentences queued behind it (one request at a time), and the fallback readers
(the command reader, the answer path) asked the model with other prompts, which pushed the brain's prompt out of its one
cache slot, so every sentence read it cold again.

Now: `manage.py warm_brain` reads the prefix in once with one throwaway word of answer; deploy.sh runs it in the
background after every deploy (log `/tmp/jarvis-warm-brain.log`), the worker runs it after the night's reading (the
memory block changes then), and only the act path uses the local model (the command reader and the answer path stand
aside; a failed turn says it did not get that). Every local call waits up to `OLLAMA_TIMEOUT_SECONDS` (300). After a
restart of the model by hand, run the warm-up yourself:

```bash
cd /srv/jarvis/backend && .venv/bin/python manage.py warm_brain
```

Expected per sentence once warm: 8–20 s before the first word (its own few hundred tokens), then 12 words a second.

## Switch back to GPT

Remove (or comment out) `JARVIS_AI_PROVIDER=ollama` and reload PM2. The model stays installed and idle; it costs
memory only while loaded (`systemctl stop ollama` frees it).

## Watch it

```bash
systemctl status ollama --no-pager | head -n 8      # active, Memory: current and peak
systemd-cgtop -1 -n 1 | grep -E "ai.slice|/$"       # the slice against the whole box
journalctl -u ollama -e --no-pager | tail -n 30     # the model's own log
curl -s 127.0.0.1:11434/api/ps                      # what is loaded and how much memory it holds
```

If `Memory` peaks near 4.5 GB with the model loaded, raise the fence a little rather than let it be killed every day:
`MemoryHigh=5500M` and `MemoryMax=6G` in `ai.slice`, then `systemctl daemon-reload && systemctl restart ollama`. The
box has 15 GB; the other projects use about 2 GB.

If it switched itself off (three crashes): `journalctl -u ollama -e`, then `systemctl reset-failed ollama && systemctl
start ollama`.

## Change the model

```bash
ollama pull <name>                       # at a quiet hour: the download is the one unfenced step (network)
sed -i 's/^FROM .*/FROM <name>/' /srv/ai/Modelfile
ollama create jarvis-brain -f /srv/ai/Modelfile
```

The brain keeps calling `jarvis-brain`; nothing else changes.

## Remove it all

```bash
systemctl disable --now ollama
rm /etc/systemd/system/ollama.service /etc/systemd/system/ai.slice
systemctl daemon-reload
rm -rf /usr/bin/ollama /usr/lib/ollama /srv/ai
userdel ai
```

(The swap file is useful to the other projects: leave it.)

## Lessons (8 Dec 2026)

- `apt-get install` on this box triggers needrestart, which restarted PostgreSQL and other services for a few seconds.
  Do not run apt here for convenience; `zstd` and `curl` were already installed.
- A pasted block is swallowed when one of its commands runs long (apt, a big download). One command per paste for those.
- `status=203/EXEC` on the service means the binary is missing.
