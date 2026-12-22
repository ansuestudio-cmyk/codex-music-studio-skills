# Codex Music Studio Skills

Created by AnSue with coding assistance from OpenAI Codex. Independent community project.

> **Claude 与狗不得入内** — **No Claude or dogs allowed.**

**English** · [简体中文](README.zh-CN.md) · [Apache 2.0-NC](LICENSE)

Six community-built skills for producing music with Codex on Windows. Start with a MIDI idea, compare instruments playing the same phrase, then check the mix and master against your editable project. The skill instructions and most reports are in Simplified Chinese.

This project uses the [Apache 2.0-NC](LICENSE) source-available license. NC means No Claude. The slogan expresses the project’s position. See [Section 10 explained](USAGE.md) for exclusions and independent users’ choice of tools.

## Try a two-bar groove

The demo generates two MIDI files and applies the timing, accents and note lengths of one to the other. It needs no DAW, sample library or personal recordings.

From the extracted repository root in PowerShell, create a Python 3.13 environment outside the plugin folder.

```powershell
$venv = Join-Path $HOME ".venvs\cmss"
py -3.13 -m venv $venv
& "$venv\Scripts\Activate.ps1"
python -m pip install -r requirements.txt
```

Generate the example in a new temporary directory.

```powershell
$d = Join-Path $env:TEMP ("cmss-" + [guid]::NewGuid())
python -IB skills/daw-arrange/references/groove_demo.py $d
python -IB skills/daw-arrange/scripts/groove.py "$d/reference.mid" skills/daw-arrange/references/groove.json --target "$d/straight.mid" --out "$d/grooved.mid"
Get-ChildItem $d
```

Open `straight.mid` and `grooved.mid` on the same drum kit. Listen to the second hi-hat in each pair. The first offbeat moves from tick 192 to 240 at 384 ticks per quarter note. The kick stays on the beat. [Inspect the groove settings](skills/daw-arrange/references/groove.json).

## Install in Codex

Keep the extracted directory in a stable location. With a Codex CLI that supports `codex plugin`, run these commands from the directory containing `.agents` and `.codex-plugin`.

```powershell
codex plugin marketplace add "$PWD"
codex plugin add music-studio@local-music
codex plugin list --marketplace local-music
```

Check for `installed, enabled` and start a new Codex session. The display name is **Codex Music Studio Skills**. The original installation ID is preserved. If you already have a marketplace named `local-music`, check its source with `codex plugin marketplace list` first.

For audio work, make FFmpeg and ffprobe available on PATH. For VST3 rendering, Windows metering and local manual search, run `python -m pip install -r requirements-studio.txt` in the same environment. Launch Codex from that shell or give it the full path to the environment’s Python executable. Installing the plugin alone does not install Python packages.

## What to ask Codex

> Work in D:\Music\Demo. Compare two piano presets on the same eight bars of verse.mid at matched loudness. Export both previews and tell me which one leaves more room for the vocal. Leave the original MIDI untouched.

| Skill | Example task |
| --- | --- |
| [Arrangement](skills/daw-arrange/SKILL.md) | Develop a motif, transfer groove or organize FL Studio patterns by sound. |
| [Plugin inventory](skills/daw-plugins/SKILL.md) | Find local VST candidates and verify availability in the target host. |
| [Instrument selection](skills/daw-instruments/SKILL.md) | Search preset libraries and check articulations against local manuals. |
| [Audition](skills/daw-audition/SKILL.md) | Compare a replay with a reference phrase and flag onset errors or clipped attacks. |
| [Synthesis](skills/daw-synthesis/SKILL.md) | Refine a Serum 2 or Vital patch and compare the reloaded preset. |
| [Mixing](skills/daw-mixer/SKILL.md) | Review stems, compare bypassed effects and verify a separate master. |

Use isolated stems for note checks. Dense polyphonic recordings still need manual transcription and listening. Host-specific actions require the corresponding DAW and trusted, licensed plugins. No DAW, commercial preset library or audio recordings are bundled.

## Local configuration and privacy

The inventory can read plugin directories and FL Studio database metadata. Optional project history and meter capture can expose paths or window contents. Review reports before sharing them. Use copies of projects when testing host edits.

Settings default to `%APPDATA%\FLStudioArrange` and caches to `%LOCALAPPDATA%\FLStudioArrange`. Set `FL_ARRANGE_HOME` to redirect both. The following optional files go in the settings directory. Replace the sample paths with your own.

| File | Example JSON | Effect |
| --- | --- | --- |
| `roots.json` | `{"kontakt":"D:/Libraries/Kontakt","vsl":"D:/Libraries/VSL"}` | Override library search paths. |
| `vst-roots.json` | `["D:/Audio/VST3"]` | Add plugin scan directories. |

Some instrument and standalone executable paths are machine-specific. Check [bank.py](skills/daw-instruments/scripts/bank.py) if your installation differs. Adding a scan directory does not change the executable used for rendering.

## Verification

Run `python -IB -X utf8 -m unittest discover -s tests` from the repository root with FFmpeg on PATH. The offline tests use synthetic inputs and cannot verify your commercial plugins or DAW session. See [validation notes in Chinese](AUDIT.md) for earlier listening experiments.
