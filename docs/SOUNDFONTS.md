# SoundFont for music rendering

`music_render` and `music_stems` play the MIDI scores through **FluidSynth** with a General MIDI SoundFont.

## Chosen: MuseScore_General.sf3 (MIT)
| | |
|---|---|
| File | `soundfonts/MuseScore_General.sf3` (39,900,972 bytes, SoundFont 3 / Ogg-compressed) |
| SHA-256 | `5b85b6c2c61d10b2b91cddd41efcce7b25cd31c8271d511c73afafbef20b6fa3` |
| Download | https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General.sf3 |
| License | MIT. The text is in `soundfonts/MuseScore_General_License.md`, a copy of https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General_License.md |
| Version | 0.2 (13 May 2020), per `MuseScore_General_Readme.md` |
| License checked | 2026-11-04 |

From the license file:
> "MuseScore_General.sf2 is shared under the MIT license as described in COPYING, as was FluidR3Mono and FluidR3 before it."
>
> "The acknowledgements and copyright notices above must be included in any derivative work."

Credits that must stay with the SoundFont: FluidR3 by Frank Wen (2000-02); FluidR3Mono by Michael Cowgill (2014-17); the MuseScore_General adaptation by S. Christian Collins (2018-19).

### Caveats
- **Rendered audio:** the MIT license covers the SoundFont itself and doesn't mention music rendered with it. In practice, using rendered audio in a commercial game is generally fine. To be safe, put a line in the game's credits, e.g. *"Music rendered with MuseScore_General SoundFont (MIT): FluidR3 by Frank Wen, FluidR3Mono by Michael Cowgill, adaptation by S. Christian Collins."* This is not legal advice. Get a review before shipping if it matters.
- **Sample provenance is mixed.** Per `MuseScore_General_Sample_Sources.csv`: the grand piano is "Public Domain (confirmed via AKAI rep.)"; some instruments use VCSL (CC0) or MIT samples; the marching percussion ("MuseScore Drumline") and temple blocks (Ethan Winer) list no license. Instruments without attribution still use FluidR3Mono samples.

### Re-downloading
```bash
mkdir -p soundfonts && cd soundfonts
curl -LO https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General.sf3
curl -LO https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General_License.md
shasum -a 256 MuseScore_General.sf3   # compare with the hash above
```
The `.sf3` file is gitignored (38 MB). The license and readme files are kept in the repo.

## Alternatives considered
| SoundFont | License | Why not the default |
|---|---|---|
| GeneralUser GS 2.0.3 (S. Christian Collins), `GeneralUser-GS.sf2`, 30.8 MB, https://github.com/mrbumpy409/GeneralUser-GS | Custom "GeneralUser GS License v2.0": "You may use GeneralUser GS without restriction for your own music creation, private or commercial." No attribution clause. | It's a custom license rather than a standard one, and the author writes: "I cannot be 100% sure where all of the samples originated." The author also asks sites not to link directly to the download files. It's a good-sounding fallback. |
| FluidR3_GM (Frank Wen) | MIT (Debian copyright file: https://metadata.ftp-master.debian.org/changelogs//main/f/fluid-soundfont/fluid-soundfont_3.1-6_copyright) | Same lineage as MuseScore_General but older, and no standalone direct download could be verified. |

## Setup
- FluidSynth: `brew install fluid-synth` (tested with 2.6.2). Kiln calls the `fluidsynth` CLI.
- To use a different SoundFont, set `KILN_SOUNDFONT=/path/to/file.sf2` in the MCP server's environment. If you switch, update this file and the game's credits.
