# Download and install PixCell (Windows)

PixCell is a small Windows launcher. The app itself runs on the ELSC cluster, so you only install the launcher.

## What you need

- Windows 10 or 11
- A university network or VPN connection
- An SSH login to the cluster that works without a password prompt

## Steps

1. Download `PixCell-Windows.zip`.
2. Right-click the zip and choose **Extract All**, then open the new folder.
3. Double-click **Install-PixCell.cmd**.
4. When asked for the SSH name, type your cluster SSH name (the one you use in `ssh <name>`), or press Enter for `elsc`.
5. When the installer says the cluster login works, double-click the **PixCell** shortcut on your Desktop.

## If something goes wrong

- **"Windows protected your PC" (SmartScreen):** click **More info**, then **Run anyway**. The app is not code-signed.
- **"Could not log in" warning:** check that you are on the university network or VPN, and that `ssh <name>` in PowerShell logs in without asking for a password.
- **"OpenSSH client was not found":** go to Settings > Apps > Optional features and add **OpenSSH Client**, then run the installer again.
- **Other errors:** the log is at `%APPDATA%\PixCell\launcher.log`.

## Uninstall

Delete `%LOCALAPPDATA%\Programs\PixCell`, `%APPDATA%\PixCell`, and the two PixCell shortcuts.
