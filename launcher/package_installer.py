"""Replace the executable(s) in the existing installer and stamp the build."""
import argparse
import hashlib
import re
from pathlib import Path
import zipfile


DEV_EXE_NAME = "PixCellDevLauncher.exe"


def patch_installer(installer: str, *, include_preview: bool) -> str:
    """Ensure Install-PixCell.ps1 installs both exes and two clickable shortcuts."""
    text = installer.replace("\r\n", "\n").replace("\r", "")
    # Drop previously injected optional shortcuts / Dev copy blocks so we can re-stamp.
    text = re.sub(r"(?ms)^        \$preview = .*?^        \$preview\.Save\(\)\n", "", text)
    text = re.sub(r"(?ms)^        \$dev = .*?^        \$dev\.Save\(\)\n", "", text)
    text = re.sub(
        r"(?ms)^\$devSource = Join-Path \$PSScriptRoot .*?\n"
        r"(?:if \(-not \(Test-Path \$devSource\)\) \{ throw .*?\n)?"
        r"\$devExe = Join-Path \$installDir .*?\n"
        r"Copy-Item \$devSource \$devExe -Force\n"
        r"(?:Write-Host \"Installed \$devExe\"\n)?",
        "",
        text,
    )

    copy_anchor = 'Write-Host "Installed $exe"'
    if copy_anchor not in text:
        raise ValueError("The installer copy template has changed.")
    copy_block = (
        f'\n$devSource = Join-Path $PSScriptRoot "{DEV_EXE_NAME}"\n'
        f'if (-not (Test-Path $devSource)) {{ throw "{DEV_EXE_NAME} must be in the same folder as this script." }}\n'
        f'$devExe = Join-Path $installDir "{DEV_EXE_NAME}"\n'
        f"Copy-Item $devSource $devExe -Force\n"
        f'Write-Host "Installed $devExe"\n'
    )
    text = text.replace(copy_anchor, copy_anchor + copy_block, 1)

    shortcut_anchor = "        $link.Save()"
    if shortcut_anchor not in text:
        raise ValueError("The installer shortcut template has changed.")
    extras = (
        f'\n        $dev = $shell.CreateShortcut((Join-Path $folder "PixCellDevLauncher.lnk"))\n'
        f"        $dev.TargetPath = $devExe\n"
        f"        $dev.WorkingDirectory = $installDir\n"
        f'        $dev.Description = "Open PixCell Development (staging data)"\n'
        f"        $dev.Save()\n"
    )
    if include_preview:
        extras += (
            '\n        $preview = $shell.CreateShortcut((Join-Path $folder "PixCell Preview.lnk"))\n'
            "        $preview.TargetPath = $exe\n"
            '        $preview.Arguments = "--preview"\n'
            "        $preview.WorkingDirectory = $installDir\n"
            '        $preview.Description = "Open a read-only preview of an older PixCell release"\n'
            "        $preview.Save()\n"
        )
    text = text.replace(shortcut_anchor, shortcut_anchor + extras, 1)
    text = text.replace(
        'Write-Host "Added PixCell shortcuts to the Desktop and Start menu."',
        'Write-Host "Added PixCell and PixCellDevLauncher shortcuts to the Desktop and Start menu."',
    )
    text = text.replace(
        'Write-Host "Done. Double-click PixCell to start."',
        'Write-Host "Done. Double-click PixCell (live) or PixCellDevLauncher (Development) to start."',
    )
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "executable",
        type=Path,
        help="Built PixCell.exe (also copied as PixCellDevLauncher.exe unless --dev-executable)",
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("build")
    parser.add_argument(
        "--dev-executable",
        type=Path,
        default=None,
        help=f"Optional separate {DEV_EXE_NAME}; defaults to the same bytes as executable",
    )
    args = parser.parse_args()
    if args.archive.resolve() == args.output.resolve():
        parser.error("Write to a separate output before replacing the source archive.")
    dev_exe = args.dev_executable or args.executable
    with zipfile.ZipFile(args.archive) as source, zipfile.ZipFile(
        args.output, "w", zipfile.ZIP_DEFLATED
    ) as output:
        for entry in source.infolist():
            if entry.filename in {"PixCell.exe", DEV_EXE_NAME, "BUILD.txt"}:
                continue
            body = source.read(entry)
            if entry.filename == "Install-PixCell.ps1":
                body = patch_installer(
                    body.decode("utf-8"), include_preview="preview" in args.build
                ).encode("utf-8")
            output.writestr(entry.filename, body)
        output.write(args.executable, "PixCell.exe")
        output.write(dev_exe, DEV_EXE_NAME)
        output.writestr("BUILD.txt", args.build + "\n")
    print(hashlib.sha256(args.output.read_bytes()).hexdigest(), args.output)


if __name__ == "__main__":
    main()
