import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { AlertTriangle, BadgeCheck, Menu, X, BarChart3, CalendarCheck, ClipboardCheck, ListChecks, ClipboardList, FileText, FolderDown, KeyRound, Lock, LogOut, Settings, Smartphone, Users, ScrollText, Database, Map, GraduationCap } from "lucide-react";
import clsx from "clsx";
import { useAuth } from "../auth/AuthContext";
import { isMeSite } from "../brand";
import AnalyticsMenu from "./AnalyticsMenu";
import ChangePasswordDialog from "./ChangePasswordDialog";
import SiteFooter from "./SiteFooter";

const roleLabel: Record<string, string> = {
  DISTRICT_DQM: "District DQM",
  REGIONAL: "Regional staff",
  NATIONAL_DQM: "National DQM",
  ADMIN: "Administrator",
  ME: "Monitoring & Evaluation",
  ME_REGIONAL: "Regional M&E Officer",
  ME_DISTRICT: "District M&E Officer",
  ME_DAILY: "Daily Evaluation Admin",
  DISTRICT_STATISTICIAN: "District Statistician",
  INCIDENT_VIEWER: "Incident Viewer",
  INCIDENT_ADMIN: "Incident Admin (CCIT-Lead)",
  NATIONAL_FC: "National Field Coordinator",
};

export default function Layout() {
  const { user, logout, can, refreshUser } = useAuth();
  const qc = useQueryClient();
  const [changePw, setChangePw] = useState(false);
  const [menu, setMenu] = useState(false);  // phones: the menu opens over the page
  const { pathname } = useLocation();
  useEffect(() => setMenu(false), [pathname]);
  const isNational = user?.role === "NATIONAL_DQM" || user?.role === "ADMIN" || user?.role === "NATIONAL_FC";
  const isRegionalUp = isNational || user?.role === "REGIONAL";
  // M&E staff work only with training evaluations: the field-monitoring manuals and the tablet app are not for them
  const isIncidentRole = user?.role === "DISTRICT_STATISTICIAN" || user?.role === "INCIDENT_VIEWER" || user?.role === "INCIDENT_ADMIN";
  const showManuals = user?.role !== "ME" && user?.role !== "ME_DAILY" && !isIncidentRole;
  const showAdmin = can("users.manage") || can("roles.manage") || can("devices.manage") || can("reference.manage") || can("settings.manage") || can("audit.view");
  const link = ({ isActive }: { isActive: boolean }) =>
    clsx("flex items-center gap-2 rounded-md px-3 py-2 text-sm", isActive ? "bg-white/15 text-white" : "text-slate-200 hover:bg-white/10");
  return (
    <div className="flex min-h-screen">
      {menu && <div className="fixed inset-0 z-20 bg-black/40 md:hidden" onClick={() => setMenu(false)} />}
      <aside className={clsx("w-60 shrink-0 flex-col bg-navy text-white md:static md:flex", menu ? "fixed inset-y-0 left-0 z-30 flex overflow-y-auto" : "hidden")}>
        <div className="px-4 py-5">
          <div className="flex items-center gap-3">
            <img src="/statsl-logo.png" alt="Statistics Sierra Leone" className="h-12 w-12 shrink-0 rounded-full bg-white" />
            <div className="text-sm font-semibold leading-tight">Statistics Sierra Leone</div>
          </div>
          <div className="mt-3 text-xs uppercase tracking-wider text-slate-300">SLPHC 2026</div>
          <div className="text-xl font-bold leading-tight">{isIncidentRole ? "Census Incident Log" : isMeSite || user?.role === "ME" || user?.role === "ME_DISTRICT" || user?.role === "ME_REGIONAL" || user?.role === "ME_DAILY" ? "Monitoring & Evaluation" : "Data Quality Management"}</div>
        </div>
        <nav className="flex-1 space-y-1 px-2">
          {(can("daily_reports.view") || can("analytics.view")) && (
            <>
              <div className="px-3 pt-1 pb-1 text-base font-bold text-white">Daily DQM reporting</div>
              {can("daily_reports.view") && <NavLink to="/dqm/reports" className={link}><ClipboardCheck size={16} /> Daily reports</NavLink>}
              {can("analytics.view") && <AnalyticsMenu />}
            </>
          )}
          {(can("exit_checkouts.view") || can("exit_checkouts.approved")) && (
            <>
              <div className="px-3 pt-5 pb-1 text-base font-bold text-white">Field exit protocol</div>
              <NavLink to="/dqm/exit" end className={link}><ClipboardCheck size={16} /> Check-outs</NavLink>
              <NavLink to={isNational ? "/dqm/exit/summary/national" : isRegionalUp ? "/dqm/exit/summary/region" : "/dqm/exit/summary/district"} className={link}><BarChart3 size={16} /> Exit summary</NavLink>
              <NavLink to="/dqm/exit/payment" className={link}><BadgeCheck size={16} /> Payment report</NavLink>
            </>
          )}
          {can("incidents.view") && (
            <>
              <div className="px-3 pt-5 pb-1 text-base font-bold text-white">Census Incident Log</div>
              <NavLink to="/incidents" end className={link}><AlertTriangle size={16} /> Incident dashboard</NavLink>
              <NavLink to="/incidents/register" className={link}><ListChecks size={16} /> Incident register</NavLink>
              {can("incidents.settings") && <NavLink to="/incidents/sa-codes" className={link}><Database size={16} /> SA codes</NavLink>}
            </>
          )}
          {(can("me.view") || can("me_daily.view") || can("me_fac.view") || can("me_kpi.view") || can("mefm.view")) && (
            <>
              <div className="px-3 pt-5 pb-1 text-base font-bold text-white">Monitoring &amp; Evaluation</div>
              {can("me.view") && <NavLink to="/me/evaluations" className={link}><GraduationCap size={16} /> Training evaluations</NavLink>}
              {can("me_daily.view") && <NavLink to="/me/daily" className={link}><CalendarCheck size={16} /> Daily Evaluation</NavLink>}
              {can("me_fac.view") && <NavLink to="/me/facilitators" className={link}><ClipboardCheck size={16} /> Facilitator assessment</NavLink>}
              {can("me_fac.view") && <NavLink to="/me/facreports" className={link}><FileText size={16} /> Facilitator daily report</NavLink>}
              {can("me_kpi.view") && <NavLink to="/me/kpi" className={link}><ClipboardList size={16} /> M&amp;E Field Tool (KPIs)</NavLink>}
              {can("mefm.view") && <NavLink to="/mefm" className={link}><Map size={16} /> Field monitoring</NavLink>}
            </>
          )}
          {showManuals && (
            <>
              <div className="px-3 pt-5 pb-1 text-base font-bold text-white">User's manuals &amp; App</div>
              <NavLink to="/resources" className={link}><FolderDown size={16} /> All manuals &amp; app</NavLink>
            </>
          )}
          {showAdmin && (
            <>
              <div className="px-3 pt-5 pb-1 text-base font-bold text-white">Administration</div>
              {can("users.manage") && <NavLink to="/admin/users" className={link}><Users size={16} /> User management</NavLink>}
              {can("roles.manage") && <NavLink to="/admin/roles" className={link}><KeyRound size={16} /> Roles and rights</NavLink>}
              {can("devices.manage") && <NavLink to="/admin/devices" className={link}><Smartphone size={16} /> Devices</NavLink>}
              {can("reference.manage") && <NavLink to="/admin/reference" className={link}><Database size={16} /> Reference lists</NavLink>}
              {can("settings.manage") && <NavLink to="/admin/settings" className={link}><Settings size={16} /> Settings</NavLink>}
              {can("audit.view") && <NavLink to="/admin/audit" className={link}><ScrollText size={16} /> Audit log</NavLink>}
            </>
          )}
        </nav>
        <div className="border-t border-white/10 px-4 py-3 text-sm">
          <div className="font-medium">{user?.full_name}</div>
          <div className="text-xs text-slate-300">{user ? roleLabel[user.role] ?? user.role : ""}</div>
          <div className="mt-2 flex gap-3">
            <button onClick={() => setChangePw(true)} className="flex items-center gap-1 text-xs text-slate-300 hover:text-white"><Lock size={14} /> Password</button>
            <button onClick={logout} className="flex items-center gap-1 text-xs text-slate-300 hover:text-white"><LogOut size={14} /> Sign out</button>
          </div>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center gap-3 bg-navy px-4 py-3 text-white md:hidden">
          <button aria-label="Menu" onClick={() => setMenu(!menu)}>{menu ? <X size={22} /> : <Menu size={22} />}</button>
          <img src="/statsl-logo.png" alt="" className="h-8 w-8 rounded-full bg-white" />
          <span className="text-sm font-semibold">Statistics Sierra Leone</span>
        </div>
        <main className="flex-1 p-4 md:p-6">
          {!user?.must_change_password && <Outlet />}
        </main>
        <SiteFooter tone="light" className="bg-white" />
      </div>
      {(changePw || user?.must_change_password) && <ChangePasswordDialog forced={!!user?.must_change_password} onClose={() => { setChangePw(false); if (user?.must_change_password) void refreshUser().then(() => qc.invalidateQueries()); }} />}
    </div>
  );
}
