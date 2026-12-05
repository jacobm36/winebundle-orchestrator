**Winebundle for Ubuntu** installs your Windows games on Linux and adds them to your
application menu, each in its own Wine setup, with no terminal needed.

### What's new in 0.2.0

- Runtime recovery for architecture-matched Visual C++, Wine Mono and DirectX
  shader compilation.
- Better failure diagnostics, including Windows minidump exception details and
  captured Wine errors.
- Boomrunner, for importing Doom, Quake, Duke Nukem 3D and their add-ons into
  the library using installed native engines.
- More complete system checks, runtime troubleshooting and desktop packaging.

### Install

Download `winebundle_*_all.deb` below, then run:

```bash
sudo apt install ~/Downloads/winebundle_*_all.deb
```

Open **Winebundle** from your application menu. Installing a newer release the same way
updates it; your games are kept. Tested on Ubuntu 24.04.
See the [Ubuntu guide](https://github.com/jacobm36/winebundle-orchestrator/blob/master/docs/UBUNTU.md).
