import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, download, qs } from "../../api/client";
import type { District, Named, OfficerCounts, OfficerReport } from "../../api/types";
import { useAuth } from "../../auth/AuthContext";
import { Card, Empty, ErrorBox, Field, Spinner } from "../../components/ui";

const STATUS: Record<string, [string, string]> = {
  QUALIFIED: ["Qualified for payment", "bg-green-100 text-green-800"],
  IN_PROGRESS: ["Pending", "bg-yellow-100 text-yellow-800"],
  NOT_STARTED: ["Not started", "bg-slate-100 text-slate-700"],
};
const SA_STATE: Record<string, string> = { COMPLETED: "Completed", ON_HOLD: "On hold", IN_CERTIFICATION: "In certification", NOT_SUBMITTED: "Not submitted" };

function Bar({ c }: { c: OfficerCounts }) {
  return (
    <div className="flex items-center gap-2">
      <div className="h-2 w-24 overflow-hidden rounded bg-slate-200"><div className="h-2 bg-green-600" style={{ width: `${c.percent}%` }} /></div>
      <span className="whitespace-nowrap text-xs">{c.percent}%</span>
    </div>
  );
}

/** Field Monitors and Zonal DQM officers with the SAs assigned to them: completed and pending, by district. */
export default function ExitOfficerReportPage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const set = (patch: Record<string, string>) => {
    const n = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) if (v) n.set(k, v); else n.delete(k);
    setParams(n, { replace: true });
  };
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState("");
  const [open, setOpen] = useState("");
  const kind = params.get("kind") === "zonal" ? "zonal" : "monitor";
  const who = kind === "zonal" ? "Zonal DQM" : "Field Monitor";
  const filters = { kind, district_id: params.get("district_id"), region_id: params.get("region_id"), search: params.get("search") };
  const report = useQuery({ queryKey: ["exit-checkouts", "officers", filters], queryFn: () => api.get<OfficerReport>(`/exit-checkouts/officer-report${qs(filters)}`), placeholderData: keepPreviousData });
  const districts = useQuery({ queryKey: ["ref", "districts"], queryFn: () => api.get<District[]>("/admin/reference/districts"), staleTime: 300_000 });
  const regions = useQuery({ queryKey: ["ref", "regions"], queryFn: () => api.get<Named[]>("/admin/reference/regions"), staleTime: 300_000 });
  const mine = districts.data?.filter((d) => !user?.district_ids || user.district_ids.includes(d.id)) ?? [];
  const r = report.data;
  const save = async (format: "xlsx" | "pdf") => {
    setBusy(format); setError(null);
    try { await download(`/exit-checkouts/officer-report/export${qs({ ...filters, format })}`, `${kind}-payment-report.${format}`); } catch (e) { setError(e); } finally { setBusy(""); }
  };
  const tile = (label: string, value: number | string) => <div className="card"><div className="text-xs uppercase text-slate-500">{label}</div><div className="text-2xl font-bold">{value}</div></div>;
  const nums = (c: OfficerCounts) => <><td className="text-right">{c.sas}</td><td className="text-right font-semibold text-green-700">{c.completed}</td><td className="text-right font-semibold">{c.pending}</td><td className="text-right">{c.in_certification}</td><td className="text-right">{c.on_hold}</td><td className="text-right">{c.not_submitted}</td><td><Bar c={c} /></td></>;
  const heads = <><th className="text-right">SAs assigned</th><th className="text-right">Completed</th><th className="text-right">Pending</th><th className="text-right">In certification</th><th className="text-right">On hold</th><th className="text-right">Not submitted</th><th>% completed</th></>;

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <Link to="/dqm/exit" className="text-sm text-navy">← Field exit protocol</Link>
          <h1 className="text-2xl font-bold">{who} payment report</h1>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-outline" disabled={!!busy} onClick={() => save("pdf")}>{busy === "pdf" ? "Preparing…" : "PDF"}</button>
          <button className="btn-outline" disabled={!!busy} onClick={() => save("xlsx")}>{busy === "xlsx" ? "Preparing…" : "Excel"}</button>
        </div>
      </div>
      <div className="mb-4 flex gap-2">
        {(["monitor", "zonal"] as const).map((k) => <button key={k} className={k === kind ? "btn" : "btn-outline"} onClick={() => { setOpen(""); set({ kind: k === "monitor" ? "" : k }); }}>{k === "monitor" ? "Field Monitors" : "Zonal DQM"}</button>)}
      </div>
      <div className="card mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        {mine.length > 1 && <Field label="Region"><select className="input" value={filters.region_id ?? ""} onChange={(e) => set({ region_id: e.target.value, district_id: "" })}><option value="">All</option>{regions.data?.filter((g) => mine.some((d) => d.region_id === g.id)).map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}</select></Field>}
        {mine.length > 1 && <Field label="District"><select className="input" value={filters.district_id ?? ""} onChange={(e) => set({ district_id: e.target.value })}><option value="">All</option>{mine.filter((d) => !filters.region_id || String(d.region_id) === filters.region_id).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></Field>}
        <Field label="Search"><input className="input" placeholder="name, phone, SA, chiefdom" defaultValue={filters.search ?? ""} onKeyDown={(e) => { if (e.key === "Enter") set({ search: (e.target as HTMLInputElement).value.trim() }); }} onBlur={(e) => { if (e.target.value.trim() !== (filters.search ?? "")) set({ search: e.target.value.trim() }); }} /></Field>
      </div>
      <ErrorBox error={error ?? report.error} />
      {report.isLoading ? <Spinner /> : r && (
        <>
          <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-6">
            {tile(`${who}s`, r.officers)}{tile("Qualified for payment", r.qualified)}{tile("SAs assigned", r.total.sas)}{tile("SAs completed", r.total.completed)}{tile("SAs pending", r.total.pending)}{tile("% completed", `${r.total.percent}%`)}
          </div>
          <Card title="Completion and pending by district" className="mb-4">
            {r.districts.length ? (
              <div className="overflow-x-auto">
                <table className="table">
                  <thead><tr><th>District</th><th className="text-right">{who}s</th><th className="text-right">Qualified</th>{heads}</tr></thead>
                  <tbody>
                    {r.districts.map((d) => (
                      <tr key={d.district_id}>
                        <td className="font-medium"><button className="text-navy underline" onClick={() => set({ district_id: String(d.district_id) })}>{d.district}</button><div className="text-xs text-slate-500">{d.region}</div></td>
                        <td className="text-right">{d.officers}</td><td className="text-right">{d.qualified}</td>{nums(d)}
                      </tr>
                    ))}
                    {r.districts.length > 1 && <tr className="bg-slate-50 font-semibold"><td>Total</td><td className="text-right">{r.officers}</td><td className="text-right">{r.qualified}</td>{nums(r.total)}</tr>}
                  </tbody>
                </table>
              </div>
            ) : <Empty text="No SAs" />}
          </Card>
          <Card title={`${r.officers} ${who}s`}>
            {r.rows.length ? (
              <div className="overflow-x-auto">
                <table className="table">
                  <thead><tr><th>{who}</th><th>District</th><th>Chiefdom(s)</th>{heads}<th>Status</th></tr></thead>
                  <tbody>
                    {r.rows.map((x) => {
                      const key = `${x.district_id}|${x.name}|${x.phone ?? ""}`;
                      return [
                        <tr key={key} className={x.assigned ? "" : "bg-red-50"}>
                          <td className="font-medium"><button className="text-left text-navy underline" onClick={() => setOpen(open === key ? "" : key)}>{x.name}</button>{x.phone && <div className="text-xs"><a className="text-navy" href={`tel:${x.phone}`}>{x.phone}</a></div>}</td>
                          <td>{x.district}</td><td className="text-xs">{x.chiefdoms}</td>{nums(x)}
                          <td>{x.assigned && <span className={`rounded px-2 py-0.5 text-xs font-semibold whitespace-nowrap ${STATUS[x.status][1]}`}>{STATUS[x.status][0]}</span>}</td>
                        </tr>,
                        open === key && (
                          <tr key={`${key}-sas`}><td colSpan={11} className="bg-slate-50">
                            <table className="table text-xs">
                              <thead><tr><th>SA code</th><th>SA name</th><th>Chiefdom</th><th>Supervisor</th><th>Status</th><th></th></tr></thead>
                              <tbody>{r.sas.filter((s) => s.officer === x.name && (s.phone ?? "") === (x.phone ?? "") && s.district === x.district).map((s) => (
                                <tr key={s.sa_code}><td>{s.sa_code}</td><td>{s.sa_name}</td><td>{s.chiefdom}</td><td>{s.supervisor}</td><td className={s.state === "COMPLETED" ? "font-semibold text-green-700" : ""}>{SA_STATE[s.state]}</td><td>{s.checkout_id && <Link className="text-navy underline" to={`/dqm/exit/${s.checkout_id}`}>Open</Link>}</td></tr>
                              ))}</tbody>
                            </table>
                          </td></tr>
                        ),
                      ];
                    })}
                  </tbody>
                </table>
              </div>
            ) : <Empty text={`No ${who}s`} />}
          </Card>
        </>
      )}
    </div>
  );
}
