import { useState, type FormEvent } from "react";
import { isAppMode, isMeSite, siteSubtitle, siteTitle } from "../brand";
import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { ErrorBox } from "../components/ui";
import SiteFooter from "../components/SiteFooter";
import { useOnline } from "./me/kpi/kpiStore";
import { hasOfflineSession } from "../auth/offlineAuth";

export default function LoginPage() {
  const { user, login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const online = useOnline();
  const from = (useLocation().state as { from?: string } | null)?.from;
  if (user) return <Navigate to={from ?? "/"} replace />;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative flex min-h-screen flex-col overflow-hidden bg-navy">
      <LoginWatermark />
      <div className="relative flex flex-1 items-center justify-center p-4">
      <form onSubmit={submit} className="relative w-full max-w-sm space-y-4 rounded-lg bg-white p-8 shadow-lg">
        <div className="flex flex-col items-center text-center">
          <img src="/statsl-logo.png" alt="Statistics Sierra Leone" className="mb-3 h-28 w-28" />
          <div className="text-sm font-semibold text-navy">Statistics Sierra Leone</div>
          <div className="mt-2 text-xs uppercase tracking-wider text-slate-500">SLPHC 2026</div>
          <h1 className="text-xl font-bold">{siteTitle}</h1>
          <p className="text-sm text-slate-500">{siteSubtitle}</p>
        </div>
        <input className="input" placeholder="Username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
        <input className="input" type="password" placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} />
        {!online && <p className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900">{username && hasOfflineSession(username) ? "No network: sign in with the password you used last time on this device." : "No network: you can sign in offline with an account that has already signed in on this device."}</p>}
        <ErrorBox error={error} />
        <button className="btn-primary w-full justify-center" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        {!isMeSite && !isAppMode && <p className="pt-2 text-center text-xs text-slate-500">The user manual and the tablet app are available after signing in.</p>}
      </form>
      </div>
      <SiteFooter tone="dark" className="relative" />
    </div>
  );
}

/** Decorative, very faint background behind the sign-in card: a small repeating pattern of
 *  census field staff silhouettes and the census emblem, tiled over the whole page. */
function LoginWatermark() {
  return (
    <div aria-hidden="true" className="pointer-events-none absolute inset-0 select-none overflow-hidden">
      <svg className="absolute inset-0 h-full w-full text-white" fill="currentColor">
        <defs>
          <pattern id="login-watermark" width="520" height="420" patternUnits="userSpaceOnUse">
            {/* two staggered rows per tile: staff group then emblem, so the pattern reads as a soft texture */}
            <g transform="translate(20 30) scale(0.32)" opacity="0.09"><StaffSilhouettes /></g>
            <image href="/census-logo.png" x="300" y="40" width="110" height="110" opacity="0.06" />
            <image href="/census-logo.png" x="60" y="250" width="110" height="110" opacity="0.06" />
            <g transform="translate(250 240) scale(0.32)" opacity="0.09"><StaffSilhouettes /></g>
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#login-watermark)" />
      </svg>
      <div className="absolute bottom-6 left-0 right-0 hidden text-center text-[11px] font-semibold uppercase tracking-[0.35em] text-white opacity-[0.22] md:block">
        Census Field Monitoring Staff · SLPHC 2026
      </div>
    </div>
  );
}

/** Three census field staff (a monitor with a tablet, a supervisor pointing, an enumerator with a clipboard), a house and a tree; 560 x 300 units. */
function StaffSilhouettes() {
  return (
    <>
      <circle cx="90" cy="50" r="21" />
      <rect x="60" y="78" width="60" height="104" rx="26" />
      <rect x="64" y="170" width="22" height="110" rx="11" />
      <rect x="94" y="170" width="22" height="110" rx="11" />
      <rect x="112" y="106" width="16" height="62" rx="8" transform="rotate(-35 120 137)" />
      <rect x="124" y="134" width="44" height="30" rx="4" transform="rotate(-12 146 149)" />
      <circle cx="250" cy="40" r="21" />
      <rect x="220" y="68" width="60" height="104" rx="26" />
      <rect x="224" y="160" width="22" height="110" rx="11" />
      <rect x="254" y="160" width="22" height="110" rx="11" />
      <rect x="272" y="84" width="16" height="78" rx="8" transform="rotate(-70 280 123)" />
      <circle cx="410" cy="56" r="21" />
      <rect x="380" y="84" width="60" height="104" rx="26" />
      <rect x="384" y="176" width="22" height="110" rx="11" />
      <rect x="414" y="176" width="22" height="110" rx="11" />
      <rect x="432" y="112" width="16" height="56" rx="8" transform="rotate(-20 440 140)" />
      <rect x="446" y="128" width="32" height="42" rx="3" />
      <rect x="454" y="122" width="16" height="9" rx="2" />
      <rect x="0" y="282" width="560" height="4" rx="2" />
      <path d="M486 282v-50l34-26 34 26v50z" />
      <circle cx="30" cy="222" r="30" />
      <rect x="26" y="240" width="8" height="42" rx="3" />
    </>
  );
}
