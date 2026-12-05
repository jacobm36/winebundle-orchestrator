# Winebundle for Batocera

Winebundle installs Windows games right on your [Batocera](https://batocera.org) machine.
Pick a game's installer, click through it, try the game, and it appears in Batocera's
**Windows** menu, ready to play with a controller. You don't need another computer, and
you don't have to edit `autorun.cmd` or `batocera.conf` yourself. See the
[README](../README.md) for an overview.

![Winebundle on Batocera, with three games in the Windows menu](images/batocera-library.png)

## Install

You need Batocera 43 (tested on 43.1) on an x86 PC, connected to the internet. On the
Batocera machine, open **F1 → Applications → xterm**, or connect over SSH
(`ssh root@batocera.local`, password `linux`), and run:

```sh
curl -fsSL https://raw.githubusercontent.com/jacobm36/winebundle-orchestrator/master/packaging/batocera/get-winebundle.sh | sh
```

This installs the newest Winebundle for Batocera into `/userdata/system/winebundle` and
adds it to **F1 → Applications** and the **Ports** menu. Run the same command again to
update; your games and settings are kept. To install a particular release, put
`WINEBUNDLE_VERSION=0.1.0` before `sh`.

## Open Winebundle

- **F1 → Applications → Winebundle** is best with a keyboard and mouse.
- **Ports → Winebundle** works with a controller: the D-pad moves between controls, A
  selects, B goes back, the left stick moves the mouse pointer, R2 clicks, and
  **Hotkey + Start** closes Winebundle.

The window fills the screen and has a **Quit** button in its header.

## Add a game

1. Copy the game's offline installer (for example GOG's `setup_<game>.exe`) to
   `/userdata/roms/windows_installers/` over the network share (`\\BATOCERA\share`) or
   from a USB drive. **Browse...** in Winebundle also shows USB drives.
2. Choose **A game installer** (or **An installed game** for a game folder you've
   copied), pick the file, then **Open the installer** and click through it.
3. Pick the game's `.exe`, select **Test the game**, play it, then choose **It works — save game**.

Winebundle installs each game into `/userdata/roms/windows/<Name>.wine/`, writes the
`autorun.cmd` Batocera needs, sets the game's Wine version in Batocera's settings, and
refreshes the game list. The game then shows up in the **Windows** menu.

![A saved game with the option to compress it](images/batocera-game-ready.png)

- **Wine versions:** Winebundle uses Batocera's own Wine builds: `wine-proton` by default,
  `wine-tkg`, or any version you've added to `/userdata/system/wine/custom/`. Choose one
  under **Wine and compatibility options** when adding a game.
- **Compress for Batocera** packs a finished game into a single `.wsquashfs` file to save
  space. Batocera keeps saves and settings separately. A compressed game can't be tested
  or changed in Winebundle afterwards.
- **Graphics card** and launching are left to Batocera: start games from its menu, and
  set the graphics card in Batocera's own settings.
- **Remove game...** takes a game out of the Windows menu and deletes its folder (or its
  compressed file).

## Uninstall

```sh
sh /userdata/system/winebundle/packaging/batocera/uninstall.sh
```

Games you added stay in Batocera's Windows menu and keep working. Winebundle's records of
them are kept, so reinstalling brings them back into its library.

## Troubleshooting

- If a game needs Microsoft Visual C++ 2015–2022, open the game in Winebundle, choose
  **Test again** if it is already saved, and open **Microsoft Visual C++ runtime
  troubleshooting**. The runtime architecture defaults to the selected EXE's
  architecture; choose x64 or x86 manually if needed, then select **Check runtime**.
  The report checks the selected executable's PE architecture, the selected runtime's
  registration and three DLLs (including `mfc140u.dll`) in the game's own Wine prefix.
  An x86 DLL does not satisfy an x64 check. Some games need both runtimes, so check each
  separately.
- If appropriate, choose **Install runtime from Microsoft**. Winebundle downloads
  Microsoft's redistributable over HTTPS, runs it silently with the selected Wine
  version, waits for completion, and checks the registration and DLL architectures
  again. The activity log records the result and installer SHA-256. Publisher
  signatures and individual DLL versions are not independently verified. An existing
  registration and these DLLs do not guarantee that every dependency or version
  required by the game is present. Back up important saves before installing.
- No runtime is installed automatically based on a game's name or architecture.
  A successful runtime check does not verify graphics or gameplay: test the game
  again and confirm it yourself. Compressed `.wsquashfs` games cannot be changed
  in Winebundle.
- If a failed launch creates a Windows minidump, Winebundle adds its exception code
  and faulting module to the activity log when available.
- Games that use D3DX shader compilation are checked for Microsoft's native
  `d3dcompiler_43.dll`. Installing detected runtimes supplies it through the
  platform winetricks installation when available. Testing is blocked before
  launch if a required native compiler is missing.
- Winebundle detects an explicit Wine `mscoree` diagnostic saying that Wine Mono
  is not installed, while generic exit status 255 failures remain ordinary errors.
  Recovery checks for Mono installed in the prefix, a shared Mono runtime supplied
  by Batocera's selected Wine, and native Microsoft .NET overrides. Native
  configuration is preserved. A verified Wine runner mapping enables Wine Mono
  installation in the same prefix; otherwise Winebundle shows shell-safe manual
  commands and keeps the full log.
- Winebundle's output is logged to `/userdata/system/logs/winebundle.log`.
- To start it over SSH with a visible mouse pointer:

  ```sh
  ssh -t root@batocera.local 'batocera-mouse show; DISPLAY=:0 python3 /userdata/system/winebundle/gui/winebundle_app.py; batocera-mouse hide'
  ```

  Ctrl+C or Ctrl+Q closes it, and so does
  `python3 /userdata/system/winebundle/gui/winebundle_app.py --quit`.

## For developers

From a checkout on another computer, `make batocera` copies your working copy to
`root@batocera.local` instead of a release (set `BATOCERA=root@<address>` for another
machine). [BATOCERA-PLAN.md](BATOCERA-PLAN.md) has the design notes and test checklist.
