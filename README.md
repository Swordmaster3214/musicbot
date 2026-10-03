# Self-Hosted Discord Music Bot

Streams from YouTube, Spotify (resolved via YouTube), and direct audio
file links. One permanent queue per server, with a length cap tied to
`MAX_QUEUE_SIZE`, full playback controls including skip-back, and a
SQLite cache that remembers songs by title for fast re-search.

## Setup (Arch / Arch-based)

1. Install system dependencies:
   ```bash
   sudo pacman -S python ffmpeg uv
   ```

2. Clone/extract the project, then set up a virtual environment:
   ```bash
   cd musicbot
   uv sync
   ```

3. Copy the env template and fill in your credentials:
   ```bash
   cp .env.example .env
   ```
   - `DISCORD_TOKEN`: from the [Discord Developer Portal](https://discord.com/developers/applications). Make sure the bot has the `applications.commands` and `bot` scopes. No privileged intents are currently required.

4. Run it:
   ```bash
   uv run bot.py
   ```

Slash commands sync automatically on startup (can take up to an hour to
show up globally the first time, instant in servers if you switch to
guild-specific sync during testing).

## Commands

| Command | Description |
|---|---|
| `/play <query>` | Search or play from a YouTube/Spotify/direct link |
| `/shuffleplay <query>` | Queue a playlist link, shuffled, without touching what's already queued |
| `/shuffle` | Toggle persistent shuffle mode for the queue |
| `/shufflemode <bag\|random>` | Choose how shuffle mode picks songs, see below |
| `/queue [page]` | View the queue |
| `/clearqueue` | Clear the upcoming queue (doesn't interrupt what's currently playing) |
| `/remove <position>` | Remove a specific track |
| `/pause` / `/resume` | Pause/resume playback |
| `/skip` | Skip current track |
| `/stop` | Stop, clear the whole queue, and reset every toggle |
| `/disconnect` | Leave voice |
| `/nowplaying` | Show current track info |
| `/loop` | Toggle looping current track |
| `/loopqueue` | Toggle looping the whole queue |
| `/autoplay` | Toggle autoplay, keeps queuing similar songs once the queue runs dry |
| `/findcached <query>` | Fuzzy search previously cached song titles |
| `/language <en\|es>` | Set the bot's response language for this server |

## Queue behavior

The queue is permanent, a song never gets removed just because it
finished playing, that's what lets you skip backward and pick up a
song that already played. It only shrinks when someone leaves voice
and their unplayed songs get pulled out, a track gets removed
directly, or the length cap (`MAX_QUEUE_SIZE`, 0 for unlimited) trims
the oldest already-played history to make room for something new.
That cap only ever evicts history, it never touches what's currently
playing or what's still upcoming.

`/shuffle` is a persistent mode toggle, like `/loop` and `/loopqueue`,
rather than a one-time reshuffle. While it's on, every song in the
queue (including ones that already played) is fair game to come up
again. `/shufflemode` picks how that actually happens:

- **Bag** (the default): shuffles the whole queue once, hands songs
  out one at a time with no repeats until everyone's had a turn, then
  reshuffles for a new lap. This is what most major music apps
  actually do under the "shuffle" label.
- **Random**: draws independently every time, with no memory of
  what's already played this lap. It's the more literal reading of
  "shuffle", but it's also the one that can produce noticeable
  clustering, the same song (or artist) coming up again sooner than
  feels random, purely by chance.

`/shuffleplay` is a separate, one-time action: it shuffles the batch
it just resolved from a playlist link before adding it to the end of
the queue, without reordering anything already sitting there.

## Language support

The bot ships with English and Spanish. Language is a per-server
setting, not per-user, so everyone in the server sees the same
language and it stays consistent no matter who ran the command last.
It defaults to English until someone runs `/language` in that server,
and the choice is stored in the same SQLite file as the song cache so
it survives restarts.

All bot-facing text lives in `i18n/strings.py`. Adding a new language
later means adding one more dict there with the same keys as the
`"en"` block.

## Project structure

```
musicbot/
├── bot.py                  entry point
├── config.py                env var loading
├── i18n/
│   └── strings.py            translated strings + lookup helper
├── cogs/music.py             slash commands (discord interface layer)
├── core/
│   ├── queue_manager.py     per-guild permanent queue, shuffle, position pointer
│   └── player.py             voice client + playback control
├── sources/
│   ├── youtube.py           yt-dlp search/stream resolution
│   ├── spotify.py           spotify metadata -> youtube resolution
│   └── direct.py             direct file links + tag reading
├── db/
│   ├── schema.sql            song cache + per-guild settings
│   └── cache.py               sqlite title/link cache + guild settings
└── utils/helpers.py           embeds, formatting
```
