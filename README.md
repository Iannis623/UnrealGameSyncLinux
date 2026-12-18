# UnrealGameSyncLinux

An independent Qt desktop client for UnrealGameSync on Linux. It uses UnrealGameSync's Perforce, workspace, and build logic through a .NET bridge built from your own Unreal Engine source checkout.

The desktop supports project and stream discovery, changelist history, selected-change sync, build and launch, sync filters, archives, build health, reviews, and scheduled sync. Some features require your team's metadata, build, or storage services.

[Download the latest release](https://github.com/Iannis623/UnrealGameSyncLinux/releases/latest) · [Installation](#build-and-install) · [Screenshots](#screenshots)

## Screenshots

The app is shown with **Skyward Relay**, a fictional Unreal project with simulated Perforce history, build results, and workspace files.

### Workspace and changelists

The synced changelist is bold, and colored badges show change types and build results. Click a build badge with a report link to open its CI report. The header includes **Open Solution…**, and the progress bar shows the changelist that was synced. Your pane sizes and log and Status details visibility are saved per workspace.

![Skyward Relay with the synced changelist in bold, colored build badges, change details, and the completed sync for CL 18420](docs/screenshots/workspace.png)

The header displays the app icon by default. To brand a project, place `Build/UnrealGameSync.png` next to its `.uproject` file.

### Themes and live preview

Preview a preset in **Project → Application settings… → Appearance**. Light and High Contrast use the same workspace layout. **Custom** lets you copy a preset and edit colors, typography, spacing, and borders before saving.

![The same simulated workspace in the Light and High Contrast presets](docs/screenshots/themes.png)

![Appearance settings showing the Custom preset and editable changelist and build badge colors](docs/screenshots/theme-customization.png)

### Sync filters

Choose a project preset, set Global categories, and override individual choices for the current workspace.

![Sync Filters dialog showing a Linux Editor preset and separate Global and Workspace checkboxes](docs/screenshots/sync-filters.png)

### Workspace cleanup

Review the suggested cleanup in a checkable folder tree. Each row shows what the cleanup will do if the item is selected.

![Clean Workspace dialog with generated cache and build files selected and a local config file and notes unchecked](docs/screenshots/workspace-cleanup.png)

## Requirements

- Linux x86-64. The desktop has been exercised on KDE.
- Python 3.10 or later, with `venv` and the system libraries used by Qt.
- A compatible Unreal Engine source checkout that you can build under your Unreal Engine license. You need the .NET 10 generation of UnrealGameSync, including its shared library, CLI, monitors, and platform dependencies. Different engine branches can have different UGS APIs.
- A .NET 10 SDK, either bundled with your Unreal source checkout or installed separately.
- Access to your project's Perforce server. Install Perforce's Linux CLI or P4V separately if you use their terminal or desktop integrations.

This repository contains the original client and adapter source. It ships without Unreal Engine source, compiled UnrealGameSync, the official Epic icon, preconfigured projects, or a runnable backend. The bridge was developed against the Unreal Engine 5.8 generation of UGS. Compatibility with every upstream release has not been established.

## Build and install

Download and extract the source archive from [GitHub Releases](https://github.com/Iannis623/UnrealGameSyncLinux/releases), or clone this repository. On Kubuntu and other Debian-based desktops, install the system dependencies once.

```bash
sudo apt install python3 python3-venv libxcb-cursor0 libxkbcommon-x11-0
```

Set up Unreal's source dependencies using the instructions for your checkout. Then run this from the extracted source or repository directory.

```bash
bash install.sh --engine /path/to/UnrealEngine/Engine
```

Pass either the checkout or its `Engine` directory. The installer uses the engine's bundled Linux .NET 10 SDK when available, then looks for `dotnet` on your PATH. Add `--dotnet /path/to/dotnet` to select an SDK explicitly. The initial build downloads Python and .NET dependencies from PyPI and NuGet.

The installer builds the bridge and its dependencies, runs the bridge's self-test, and adds **UnrealGameSyncLinux** to your application menu. It installs per user and preserves your existing configuration. Launch it with `unrealgamesynclinux` or `~/.local/bin/unrealgamesynclinux`. The previous `kubuntu-ugs` command works as an alias.

### Debian package

On Kubuntu and other Debian-based desktops, build the amd64 launcher package with `python3 packaging/debian/build.py`. Install the resulting `.deb` from `dist/` with `sudo apt install ./dist/<package-name>.deb`.

Open **UnrealGameSyncLinux** from the app menu. For a first installation, select your prepared Unreal Engine source checkout. Setup opens a terminal to build the bridge and install the app for your account. You can also run `/usr/bin/unrealgamesynclinux --setup --engine /path/to/UnrealEngine` from a terminal. The running app uses **Check for updates** for subsequent source updates.

## Update

Choose **Project → Check for updates…** to check GitHub for a newer stable release. The app verifies the source archive before starting the installer in your terminal, using the Unreal Engine checkout from your last source install. Reopen the app when the terminal reports that installation succeeded. The right edge of the menu bar and **Help → About** show the installed version.

If you are upgrading from v1.1.4 or earlier, install the current release manually once. Teams can configure their own package manifest URLs in **Application settings**.

## Open your project

1. Choose **Project → Open project / workspace**. Select a local Unreal project or browse a Perforce workspace.
2. Provide your Perforce server and user if they are not already configured. When a ticket is missing or expired, sign in with the password prompt. UnrealGameSyncLinux reconnects after sign-in and Perforce manages the ticket. For SSO, use **Project → Perforce SSO / terminal login…**, then **Open / reconnect**.
3. If your team has a metadata API or Horde endpoint, enter its base URL in the workspace settings. Perforce history works independently of these optional services.
4. Scroll to the bottom of the changelist list and choose **Show more…** to fetch older history. **Options → Sync filters** lets you toggle Global and Workspace categories. Project presets are read from your connected project.
5. Use **Open Solution…** to pick an existing Unreal-generated `.sln`, `.slnf`, `.slnx`, or `.code-workspace` file. It opens in your default application for that file type. To choose another IDE, set a **Linux IDE command** such as `rider {solution}` or `code {solution}` in **Application settings**.
6. Configure Linux equivalents for optional editor, SDK, and custom-tool workflows. Review workspace cleanup candidates before selecting anything to delete.

## Appearance

Open **Project → Application settings… → Appearance** to preview a theme. **Default** is the original app theme, and **System** uses your desktop’s colors. The built-in presets share the same sizing and spacing. **Custom** lets you copy a preset and edit the palette, badge colors, typeface, spacing, corners, and borders. Choose **OK** to save or **Cancel** to restore your previous theme.

Each workspace remembers the pane sizes and whether its log and **Status details** drawer are open, including after a restart.

## Develop and test

You can test the frontend without connecting to a server:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests
```

To keep a backend build in the development checkout, run `python3 build_backend.py --engine /path/to/UnrealEngine/Engine`. You can test it with `./runtime/UgsBridge --self-test`, install it with `bash install.sh`, or start the development frontend with `UGS_BRIDGE="$PWD/runtime/UgsBridge" python -m unrealgamesynclinux`.

## Publishing and contributions

Publish this source tree. Locally built runtimes can contain licensed engine components and deployment settings, so keep `runtime/` and `work/` out of this public repository and its GitHub Releases. Follow [Epic's Unreal Engine license](https://www.unrealengine.com/eula/unreal) and the terms of any other components when distributing a built package.

For in-app updates, attach a source ZIP built from the reviewed release tag. The updater uses the versioned filename and the SHA-256 digest GitHub records for uploaded release assets.

```bash
version=1.1.6
name="UnrealGameSyncLinux-${version}"
git archive --format=zip --prefix="${name}/" --output="${name}-source.zip" "v${version}"
```

Keep Perforce tickets, workspace profiles, project paths, server names, and unsanitized logs or screenshots out of issues, pull requests, and commits. Use placeholder values or a disposable local Perforce server in examples.

The original client, bridge adapter source, and neutral icon are available under the [MIT license](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.txt). Unreal and Unreal Engine are trademarks of Epic Games, Inc. This is an independent project with no affiliation with Epic Games.
