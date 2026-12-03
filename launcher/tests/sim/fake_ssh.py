"""Stand-in for ssh: runs remote scripts inside WSL and forwards tunnel ports locally."""
import socket
import subprocess
import sys
import threading

args = sys.argv[1:]
if "-N" in args:
    spec = args[args.index("-L") + 1].split(":")
    local_port, remote_port = int(spec[1]), int(spec[3])
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", local_port))
    server.listen(16)

    def pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

    while True:
        client, _ = server.accept()
        try:
            upstream = socket.create_connection(("127.0.0.1", remote_port), timeout=5)
        except OSError:
            client.close()
            continue
        threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
        threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
else:
    script = sys.stdin.buffer.read()
    result = subprocess.run(
        ["wsl", "env", "PATH=/tmp/pixsim/bin:/usr/local/bin:/usr/bin:/bin", "bash", "-s"],
        input=script, capture_output=True)
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    sys.exit(result.returncode)
