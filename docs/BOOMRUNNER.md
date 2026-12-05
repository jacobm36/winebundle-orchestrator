# Boomrunner: Doom, Quake and Duke Nukem 3D

Boomrunner is available as a standalone Linux desktop app, with its own red theme,
application-menu entry and library. Its import tools are also included in Winebundle.
It takes a classic id Software or 3D Realms release (a
GOG installer, a disc image, a Steam folder or the loose data files) and keeps only the game
data: the Doom WADs, the Quake paks or Duke Nukem 3D's GRP. Everything else is thrown away.
The files go into your game folders, ready for whatever engine or source port you use.

If you like, Boomrunner also adds each game to your library, with menu and desktop
shortcuts, to play with an engine that's already on your computer. That part is optional,
and you don't need an engine to use Boomrunner.

Nothing from the original release is run, and Boomrunner doesn't use Wine.

## Installing the standalone app (Ubuntu / Debian)

From this checkout, build the separate package:

```sh
make boomrunner-deb
sudo apt install ./dist/boomrunner_*_all.deb
```

Open **Boomrunner** from the application menu, or run `boomrunner`.
Winebundle does not need to be installed. The package does not request Wine or
winetricks; it recommends innoextract and 7-Zip for unpacking releases.
Engines and commercial game data are not included.

To try it directly from a checkout, run `bin/boomrunner`. Use
`bin/boomrunner --install-menu-entry` to add that checkout to your application menu
(`--remove-menu-entry` removes it). `--browser` uses a browser instead of a native window,
and `--quit` closes an existing Boomrunner window without closing Winebundle.
If you later install the package, first remove the checkout's menu entry so it does not
take precedence over the packaged one.

### Existing Winebundle games

The standalone library and preferences are separate, under
`$XDG_DATA_HOME/boomrunner` (normally `~/.local/share/boomrunner`).
Winebundle's existing library, launchers and game files are left untouched.

To add an existing classic game, choose its game folder in Boomrunner and scan it.
Keep the destination set to that same game folder. Identical files are not recopied;
choose an engine and add it to the library. Standalone shortcuts have different filenames,
so they do not overwrite Winebundle's shortcuts. Both entries can coexist; remove the
old entry from Winebundle if you no longer want it. Removing either library entry
keeps your game data and saves.

| Game | Data kept | Engines Boomrunner finds |
|---|---|---|
| Doom, The Ultimate Doom, Doom II, No Rest for the Living, Final Doom (TNT, Plutonia) | `DOOM.WAD`, `DOOM2.WAD`, `NERVE.WAD`, `TNT.WAD`, `PLUTONIA.WAD` | UZDoom, GZDoom (including Flatpak and Snap), DSDA-Doom, Woof!, Crispy Doom, Chocolate Doom |
| Quake, Scourge of Armagon, Dissolution of Eternity | `id1/pak0-1.pak`, `hipnotic/`, `rogue/`, CD music as `music/trackNN.ogg` | Ironwail, vkQuake (including AppImages in `~/Applications`), QuakeSpasm |
| Quake II, The Reckoning, Ground Zero | `baseq2/pak0-2.pak`, `xatrix/`, `rogue/`, music | Yamagi Quake II |
| Quake III Arena, Team Arena | `baseq3/pak0-8.pk3`, `missionpack/` | ioquake3, Quake3e |
| Duke Nukem 3D | `DUKE3D.GRP`, `DUKE.RTS` | EDuke32 (on your PATH, or in the game folder) |

<table>
  <tr>
    <td width="50%"><img src="images/boomrunner-add.png" alt="Boomrunner found Doom II and Quake in a folder, with game folders and engines filled in"></td>
    <td width="50%"><img src="images/boomrunner-library.png" alt="Boomrunner games in the Winebundle library, ready to play"></td>
  </tr>
  <tr>
    <td align="center">Boomrunner shows what it found, where it goes and how it plays.</td>
    <td align="center">The games join your library, next to your Windows games.</td>
  </tr>
</table>

## Adding games

1. In Boomrunner, choose **Add a classic game**. In Winebundle, choose
   **Doom, Quake or Duke Nukem 3D**.
2. Choose where the game is: a GOG `setup_*.exe`, a disc image (`.iso`), a `.zip`, a
   Steam game folder, or a data file such as `DOOM2.WAD`. In the file picker, select a
   file, or open a folder and select **Choose** to use the whole folder.
3. Select **Look for game files**. Installers are unpacked into a temporary folder first,
   which can take a few minutes for a large one.
4. Check what Boomrunner found:
   - **Games**: the games and mission packs found. Untick any you don't want.
   - **Game folder**: where the files go. Boomrunner suggests a folder that already holds
     that game, such as `~/Games/Quake`, or `~/Games/<game>` if there isn't one.
   - **Add to my library to play**: ticked when an engine for that game is installed.
     Each game and mission pack then gets its own library entry, and **Play with** chooses
     the engine. Untick it to just copy the files. If no engine is installed, the files are
     only copied.
   - The file list shows what will be copied, and what's already there.
5. Select **Copy files** (or **Copy files and add to library**). Only the data files are
   copied, and the temporary folder is deleted.

Boomrunner never overwrites a file you already have. If your copy differs, it's kept,
unless you tick **Replace my existing files that differ**. Files that are already identical
aren't copied again, so you can also point Boomrunner at a game folder you set up yourself
to just add it to the library. That's also how to add games to the library later, after
installing an engine.

Mission packs need their base game. If Quake isn't in the game folder yet, add it from the
same source first, or choose a game folder that has it.

## Playing, changing and removing

Select **Play** in the library, or use the application menu or desktop shortcut. Each game
has its own launcher, so shortcuts work without Winebundle open.

**Details** lets you switch engine, add or remove shortcuts and remove the game.
Removing a game removes its library entry and shortcuts only. **The game files stay**,
because your mods and other games (such as Quake mods in the same `id1` folder) use them.
Delete them yourself from the game folder if you don't need them.

## What you need

- **An engine**, only if you want to play from the library. Boomrunner doesn't install
  engines. Flatpak engines are given access to the game folder automatically.
- **innoextract** for GOG installers and **7-Zip** for disc images and archives. The
  Winebundle package installs both by default; from a checkout, run
  `sudo apt install innoextract 7zip`. The **System check** page shows whether
  innoextract is installed and which engines were found.

Boomrunner recognises files by their contents as well as their names, so a renamed or
fake file isn't mistaken for game data. Checksums only label known versions (such as
"Doom II v1.9"); unknown versions are still used. Shareware versions are added with a
note that only the free episode is included.

## Not included yet

- CD audio tracks on disc images, or GOG's `game.gog`/`game.cue` CD images. Only music
  that's already `trackNN.ogg` is copied.
- Doom II's Master Levels and other add-on WADs, apart from No Rest for the Living.
- Batocera. Boomrunner is hidden there for now.
