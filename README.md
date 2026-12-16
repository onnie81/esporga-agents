# esporga-agents

The device side of Esporga. An agent runs on a test device, enrolls with an Esporga server, polls it for jobs, runs
each job with [esporga-runner](https://github.com/onnie81/esporga-runner) and uploads the frame times, screenshots and
logs.

| Folder | Platform |
|---|---|
| `android/` | Android 10 and newer, arm64 (Kotlin app) |
| `desktop/linux/` | Linux x86_64 and aarch64 (Python 3.8+, standard library only) |
| `desktop/windows/` | Windows 10 and newer, x86_64 (Python, shipped with the embeddable CPython) |
| `spruce/` | SpruceOS handhelds, aarch64 (the Linux agent with its own glibc and CPython) |

## Enrollment

On first start an agent asks the server to enroll and shows a six-character code. Approve it on the server:

```
esporga.py approve <code> --name <device name>
```

The agent then gets a token and starts taking jobs for that name.

## ROMs

The agent uses its own copy of a ROM. A job gives the ROM's SHA-256 and size (and on Android, the title ID for the same
game in another format); the agent looks for a matching file in its ROM folders. If it has none and the operator lets the
server send ROMs to this device, the server uploads it into the ROM folder chosen at install, where it stays for later
jobs. If it has none and the server does not send it, the job ends as `no-rom`.

ROM folders searched:

- Android: everything on the internal storage and SD cards (the agent needs All files access). ROMs the server sends go
  to the ROM folder set in the app, `Esporga/ROMs` on the internal storage by default.
- Linux: `~/Emulation/roms/n3ds`, `~/Emulation/roms/3ds`, `~/ROMs`, `~/roms`, and the folder chosen at install.
- Windows: `<drive>:\Emulation\roms\n3ds`, `<drive>:\RetroBat\roms\3ds`, `~\ROMs`, and the folder chosen at install.
- SpruceOS: `/mnt/SDCARD/Roms/3DS`, `/mnt/SDCARD/Roms/N3DS`, and the folder chosen at install.

## Build

The packages need a built runner. By default the scripts use an esporga-runner checkout beside this one (`../runner`
or `../esporga-runner`); `ESPORGA_RUNNER_DIR` or `RUNNER` point elsewhere. Every script writes to `dist/` next to it.

Android (SDK with NDK r28, JDK 17+, CMake, Ninja). A debug build needs no keystore; a release build asks for the
keystore passwords:

```
ANDROID_HOME=~/Android/Sdk android/build.sh debug
ANDROID_HOME=~/Android/Sdk ESPORGA_KEYSTORE=~/keys/esporga.jks android/build.sh release
```

Linux, after building the runner in its `build/`:

```
desktop/linux/package.sh
```

Windows, after building the runner for Windows in its `build-windows/` (MinGW-w64). The script downloads the CPython
embeddable package from python.org unless `PYZIP` points at one:

```
desktop/windows/package.sh
```

SpruceOS, after building the runner for aarch64 in its `build-aarch64/` (`g++-aarch64-linux-gnu`). The script takes
glibc and libstdc++ from the cross sysroot and downloads CPython from python-build-standalone unless `PY_TGZ` points at
one:

```
spruce/package.sh
```

## Install

The server serves the install scripts and the packages built above: `linux` with `linux/latest-<arch>`, `windows` with
`windows/latest-x86_64`, `spruce` with `spruce/latest-aarch64`. Each install script asks for the server URL unless the
server filled it in, and for the ROM folder that keeps the ROMs the server sends.

```
curl -fsSL <server>/linux | bash                    # Linux, per user, systemd user unit
irm <server>/windows | iex                          # Windows, per user, scheduled task
curl -fsSL <server>/spruce | sh                     # SpruceOS, on the device
```

Run the same command again to update in place. `rom-folder` chooses the ROM folder again; `uninstall` (Linux,
Windows) removes the agent.

On Android, install the APK, open it, enter the server URL and the ROM folder, and grant All files access,
unrestricted battery and display over apps.

## Configuration

The desktop agents read `agent.json` (Linux: `~/.config/esporga/agent.json`, Windows and SpruceOS: the data folder).

| Key | Meaning |
|---|---|
| `server` | Server URL. `ESPORGA_SERVER` overrides it. |
| `rom_dirs` | Where to look for ROMs. Globs work on Linux, `*:` stands for every drive on Windows. |
| `rom_store` | The ROM folder chosen at install: searched too, and where ROMs the server sends are kept. |
| `pause_when_gaming` | Take no jobs while a game or emulator is running. |
| `require_ac` | Take no jobs on battery. |
| `require_process` | Take jobs only while one of these processes runs. |
| `job_start_cmd`, `job_end_cmd` | Commands run around each job. |
| `api` (Linux) | `vulkan` or `gles`. |
| `vk_device` (Windows) | Vulkan device name to use when there are several. |
| `cache_gb` | Size of the download and shader caches. ROMs are not part of it. |
| `min_free_gb` (Windows) | Free space to leave on the ROM folder's drive when the server sends a ROM. |

## License

MIT. See [LICENSE](LICENSE).
