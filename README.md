# Article to podcast with ElevenLabs

Turn articles, newsletters and RSS feeds into podcast episodes you can listen to on a walk. It is one Python file with no dependencies.

You see a preview and the character count first. Nothing is sent to ElevenLabs until you add `--make` and type `yes`.

## Use it

You need Python 3.9 or newer.

```bash
curl -O https://raw.githubusercontent.com/aivoicedb/article-to-podcast-elevenlabs/main/article2podcast.py
python article2podcast.py https://www.paulgraham.com/greatwork.html
```

In PowerShell, use `curl.exe` instead of `curl`.

```text
How to Do Great Work
  66,532 characters, about 57 min
  Starts: How to Do Great Work. July 2023 If you collected lists of techniques for doing great work
  Ends:   t Suri, Harj Taggar, Garry Tan, and my younger son for suggestions and for reading drafts.

Voice: marcus (news, tech and business). Model: eleven_v4.
To create: 66,517 characters.
This voice uses 2x credits, though that can vary by plan. For the standard rate, use --voice miles.
Nothing was sent. Add --make to create the audio.
```

Add `--show` to read the full text before you pay for it. Then make the episode:

```bash
export ELEVENLABS_API_KEY=your_key
python article2podcast.py https://example.com/article --make
```

In PowerShell, set the key with `$env:ELEVENLABS_API_KEY = "your_key"`. Episodes are saved to a `podcast` folder. Use `--out` to pick another.

You can mix several sources in one command:

```bash
python article2podcast.py https://example.com/feed.xml notes.md newsletter.html
```

From a feed, it takes the three newest entries. Change that with `--latest 5`. Articles you already made are skipped, so you can run the same command every morning.

## Listen in a podcast app

Add `--site` with the web address where you will put the folder:

```bash
python article2podcast.py https://example.com/feed.xml --make --site https://files.example.com/podcast
```

This also writes `feed.xml`. Upload the MP3s and `feed.xml` (not the `parts` folder), then add the feed address to your podcast app. The feed asks podcast directories not to list it, but anyone with the address can open it.

## Voices

| Name | Good for | Listen |
| --- | --- | --- |
| `marcus` (default, 2x credits) | News, tech and business | [Marcus](https://aivoicedb.com/voices/marcus) |
| `colby` (2x credits) | Essays, history and long reads. Warm Southern accent | [Colby](https://aivoicedb.com/voices/colby) |
| `tim-hook` (2x credits) | Short, high-energy pieces | [Tim Hook](https://aivoicedb.com/voices/tim-hook) |
| `miles` | Relaxed, chatty newsletters | [Miles](https://aivoicedb.com/voices/miles) |
| `don` | Steady long reads | [Don](https://aivoicedb.com/voices/don) |

The 2x rate can vary by plan. Miles and Don use the standard rate.

These are ElevenLabs Voice Library voices, so they need a paid ElevenLabs plan over the API. A Free key gets a 402 error. To use any other voice, pass its ID to `--voice`.

Avoid ElevenLabs Default voices such as George and Sarah. They expire on December 31, 2026.

## Good to know

- Other people's articles belong to them. Keep that audio for yourself unless you have permission to share it.
- Pages that need a sign-in or JavaScript won't work. Save the text to a `.txt` file and use that.
- It skips menus, tables, code and link lists. Some sites still leave a stray line, so check with `--show`.
- Finished parts are kept in `podcast/parts`. If a run stops, run it again and you won't pay for them twice.
- The default model is `eleven_v4`. Use `--model` to change it. `--help` lists every option.
- The minutes are estimates. See [voices for podcasts](https://aivoicedb.com/guides/podcasts-and-ai-companions) and [what text to speech costs](https://aivoicedb.com/cost/text-to-speech).

## Who makes this

[AIVoiceDB](https://aivoicedb.com) is independent and not affiliated with ElevenLabs. We promote the five voices above and may earn rewards when you use them. Marcus, Colby and Tim Hook earn us more.

Claude Code helped write this tool. The tests use a fake ElevenLabs server, so they cost nothing: `python -m unittest discover -s tests`. We have not run it against the real API yet, so start with one short article and tell us if something is off.

For whole books, see [epub-to-audiobook-elevenlabs](https://github.com/aivoicedb/epub-to-audiobook-elevenlabs). For a two-host news show, see [daily-ai-podcast-generator-2027](https://github.com/aivoicedb/daily-ai-podcast-generator-2027).
