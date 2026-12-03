PixCell for Windows
===================

PixCell.exe is a small launcher. The app itself (server, data, models) stays on
the ELSC cluster. Double-click PixCell and it will find your running cluster
node (or request a new one), open a secure tunnel and show the app in its own
window. It stays connected until you close that window, and reconnects after
network drops or sleep.

Install
-------
1. Unzip this folder anywhere.
2. Double-click Install-PixCell.cmd. It copies the app, asks for your cluster
   SSH name (press Enter for "elsc"), checks the login and adds a PixCell
   shortcut to your Desktop and Start menu.
3. Double-click the PixCell shortcut.

Before the first run
--------------------
- Be on the university network or VPN.
- "ssh <name>" must log in from PowerShell WITHOUT asking for a password
  (an SSH key, loaded in ssh-agent if it has a passphrase). Windows 10/11
  include the OpenSSH client; if the installer cannot find it, turn on
  "OpenSSH Client" under Settings > Apps > Optional features.
- Windows SmartScreen may warn that the app is unrecognized because it is not
  code-signed. Choose "More info" and then "Run anyway".

Notes
-----
- The launcher signs in through a one-time code issued from the cluster, as
  the pilot's owner account. Use it only if that is the account you should use.
- Closing the app window disconnects. The cluster node keeps running so the
  next start is fast.
- Settings: %APPDATA%\PixCell\launcher.json   Log: %APPDATA%\PixCell\launcher.log
- Uninstall: delete %LOCALAPPDATA%\Programs\PixCell, %APPDATA%\PixCell and the
  two PixCell shortcuts.
