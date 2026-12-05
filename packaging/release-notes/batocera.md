**Winebundle for Batocera** installs Windows games right on your Batocera machine and adds
them to Batocera's **Windows** menu, ready to play with a controller.

### What's new in 0.2.0

- Architecture-aware Visual C++ runtime detection and repair.
- Wine Mono recovery with package verification and manual recovery commands.
- Detection and repair for DirectX shader compiler failures.
- Better failure diagnostics, including Windows minidump exception details.
- Boomrunner's expanded game import flow on systems that support native engines.

### Install or update

On the Batocera machine (over SSH, or in F1 → Applications → xterm), run:

```sh
curl -fsSL https://raw.githubusercontent.com/jacobm36/winebundle-orchestrator/master/packaging/batocera/get-winebundle.sh | sh
```

Then open **Winebundle** from F1 → Applications or from **Ports**. Running the command
again updates it; your games are kept. Tested on Batocera 43 (x86 PC).
See the [Batocera guide](https://github.com/jacobm36/winebundle-orchestrator/blob/master/docs/BATOCERA.md).
