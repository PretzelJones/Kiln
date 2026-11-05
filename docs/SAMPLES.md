# CC0 / public-domain sample sources

`sample_import` accepts only **CC0** or **public domain** audio. This page lists where to find it, sorted by how much checking you need to do.

Each license page below was read on **2026-11-04**. Sites change their terms, so check the license on the page you download from at the time you download.

## All CC0: no per-file checking needed

### Kenney: kenney.nl
- Audio packs: https://kenney.nl/assets/category:Audio (Casino Audio, Sci-fi Sounds, Interface Sounds, Impact Sounds, Voiceover Pack (Fighter), Voiceover Pack, Music Jingles, RPG Audio, Digital Audio, UI Audio)
- License page: https://kenney.nl/support
  > "Yes, all game assets on the asset pages are public domain licensed (CC0). You're free to use them, even in commercial projects."
- Attribution is optional ("mentioning 'Kenney'"). Don't use their logo.

## Mixed licenses: filter to CC0 and check every file

### Freesound: freesound.org
- License FAQ: https://freesound.org/help/faq/
  > "zero (cc0): http://creativecommons.org/publicdomain/zero/1.0/" … "for the 'zero' license you can do pretty much what you want with the sound."
- In search, set the **License** filter to **Creative Commons 0**. Then confirm the license line on each sound's page before downloading.
- Avoid: CC-BY (needs attribution, rejected by Kiln), CC-BY-NC (non-commercial), and the legacy "Sampling+". The "Free Cultural Works" filter includes CC-BY too, so it isn't enough on its own.
- Even under CC0, you can't claim you made the sound.

### Wikimedia Commons: commons.wikimedia.org
- Licensing policy: https://commons.wikimedia.org/wiki/Commons:Licensing
  > "Wikimedia Commons only accepts media that are explicitly freely licensed, or that are in the public domain in at least the United States and in the source country of the work."
- Commons also accepts CC BY and CC BY-SA. Read each file's license box and import only CC0 or "public domain" files. Some files are public domain in one country only, so prefer files marked PD worldwide or CC0.

### Pixabay sound effects: pixabay.com/sound-effects
- Terms: https://pixabay.com/service/terms/ (updated 20 Oct 2026). License summary: https://pixabay.com/service/license-summary/
  > §4: "CC0 Content on the Service is any content which lists a "Published date" prior to January 9, 2019."
- Only items with a **Published date before 9 Jan 2019** are CC0. Everything newer is under the Pixabay Content License, which Kiln rejects. There's no filter for this, so check the date on each item.

## Not CC0: don't import
| Site | What the license actually is | Page read |
|---|---|---|
| Sonniss GDC Game Audio Bundle | Custom EULA: commercial use allowed, but no redistribution as sound effects and no AI training. Copyright stays with the creators. | https://sonniss.com/gdc-bundle-license/ |
| SoundBible | The sounds checked were labelled "Attribution 3.0" (CC BY 3.0) | https://soundbible.com/royalty-free-sounds-1.html |

## Not verified: check these yourself
These are well-known sources, but their license pages couldn't be read automatically (the sites blocked automated access), so I haven't confirmed their terms:
- **OpenGameArt** (opengameart.org): a mix of licenses. Look for "CC0" in each asset's License field.
- **BBC Sound Effects** (sound-effects.bbcrewind.co.uk): uses its own licence. Read it before assuming anything.
- **Internet Archive**: collections vary. Use only items whose page states CC0 or Public Domain Mark.

## Importing
```
sample_import(path="~/Downloads/impact_heavy_001.ogg",
              license="CC0",
              source_url="https://kenney.nl/assets/impact-sounds")
```
- Accepted spellings: `CC0`, `CC0-1.0`, `CC0 1.0 Universal`, `Creative Commons 0`, `Public Domain`, `PD`, `Public Domain Mark`.
- The manifest stores the normalized license (`CC0-1.0` or `Public-Domain`) and the `source_url`. Every asset made from the sample with `sample_process` inherits both.
- The untouched original file is kept with the asset.
