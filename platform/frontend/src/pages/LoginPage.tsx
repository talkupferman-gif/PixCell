import { FormEvent, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api, setToken } from "../lib/api";

export default function LoginPage() {
  const nav = useNavigate();
  const location = useLocation();
  const returnTo = location.state?.returnTo;
  const sshRequest = useRef(false);
  const [connecting, setConnecting] = useState(() => new URLSearchParams(location.hash.slice(1)).has("ssh"));
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [selfService,setSelfService] = useState(false);
  const [signup,setSignup] = useState(false);
  const [busy,setBusy] = useState(false);
  useEffect(() => {
    api<{self_service:boolean}>("/api/auth/access")
      .then(options => setSelfService(options.self_service))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(location.hash.slice(1));
    const code = params.get("ssh");
    if (!code || sshRequest.current) return;
    sshRequest.current = true;
    window.history.replaceState(window.history.state, "", location.pathname);
    const next = params.get("next") || "/";
    const destination = /^\/(?![\\/])/.test(next) ? next : "/";
    api<{ access_token: string }>("/api/auth/ssh-login", {
      method: "POST",
      body: JSON.stringify({ code }),
    }).then(({ access_token }) => {
      setToken(access_token);
      nav(destination, { replace: true });
    }).catch(() => {
      setError("SSH sign-in did not complete. Open the app again with the pilot launcher.");
      setConnecting(false);
    });
  }, [location.hash, location.pathname, nav]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    await authenticate(signup ? "signup" : "login");
  }

  async function authenticate(mode: "login" | "signup" | "guest") {
    setError("");
    setBusy(true);
    try {
      const res = await api<{ access_token: string }>(`/api/auth/${mode}`, {
        method: "POST",
        body: mode === "guest" ? undefined : JSON.stringify({ username, password }),
      });
      setToken(res.access_token);
      const destination = typeof returnTo === "string" && /^\/(?![\\/])/.test(returnTo) ? returnTo : "/";
      nav(destination, { replace: true });
    } catch (err: any) {
      setError(String(err.message || err));
    } finally {
      setBusy(false);
    }
  }

  if (connecting) {
    return (
      <div className="login-shell">
        <p role="status" className="login card">
          Signing in through SSH…
        </p>
      </div>
    );
  }

  return (
    <div className="login-shell">
    <form className="login card" onSubmit={onSubmit}>
      <h1 className="brand">{signup ? "Create your PixCell account" : "PixCell"}</h1>
      <p className="muted">Cluster annotation for SVS focal stacks</p>
      <input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="Username" autoComplete="username" required />
      <input
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        placeholder="Password"
        autoComplete={signup ? "new-password" : "current-password"}
        minLength={signup ? 12 : undefined} maxLength={signup ? 128 : undefined}
        required
      />
      {error && <div className="status-pill bad">{error}</div>}
      {signup && <p>Use a password with at least 12 characters.</p>}
      <button className="primary" type="submit" disabled={busy}>{signup ? "Create account" : "Sign in"}</button>
      {selfService && <>
        <button type="button" disabled={busy} onClick={()=>{setSignup(!signup);setError("");}}>
          {signup ? "Back to sign in" : "Create account"}
        </button>
        {!signup && <button type="button" disabled={busy} onClick={()=>authenticate("guest")}>Continue as guest</button>}
      </>}
    </form>
    </div>
  );
}
