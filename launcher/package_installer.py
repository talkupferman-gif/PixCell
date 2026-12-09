"""Replace the executable in the existing installer and stamp the build."""
import argparse
import hashlib
from pathlib import Path
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("executable", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("build")
    args = parser.parse_args()
    if args.archive.resolve() == args.output.resolve():
        parser.error("Write to a separate output before replacing the source archive.")
    with zipfile.ZipFile(args.archive) as source, zipfile.ZipFile(
        args.output, "w", zipfile.ZIP_DEFLATED
    ) as output:
        for entry in source.infolist():
            if entry.filename not in {"PixCell.exe", "BUILD.txt"}:
                body = source.read(entry)
                if entry.filename == "Install-PixCell.ps1" and "preview" in args.build:
                    installer = body.decode("utf-8").replace("\r\n", "\n").replace("\r", "")
                    anchor = '        $link.Save()'
                    shortcut = """
        $preview = $shell.CreateShortcut((Join-Path $folder "PixCell Preview.lnk"))
        $preview.TargetPath = $exe
        $preview.Arguments = "--preview"
        $preview.WorkingDirectory = $installDir
        $preview.Description = "Open a read-only preview of an older PixCell release"
        $preview.Save()
"""
                    if "PixCell Preview.lnk" not in installer:
                        if anchor not in installer:
                            raise ValueError("The installer shortcut template has changed.")
                        installer = installer.replace(anchor, anchor + "\n" + shortcut, 1)
                    body = installer.encode("utf-8")
                if entry.filename == "Install-PixCell.ps1" and "preview" not in args.build:
                    import re
                    installer = body.decode("utf-8")
                    installer = re.sub(r"(?ms)^        \$preview = .*?^        \$preview\.Save\(\)\r?\n", "", installer)
                    body = installer.encode("utf-8")
                output.writestr(entry.filename, body)
        output.write(args.executable, "PixCell.exe")
        output.writestr("BUILD.txt", args.build + "\n")
    print(hashlib.sha256(args.output.read_bytes()).hexdigest(), args.output)


if __name__ == "__main__":
    main()
