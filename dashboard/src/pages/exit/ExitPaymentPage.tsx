import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { QrCode } from "lucide-react";
import { api, download, fmtDate, qs } from "../../api/client";
import type { District, Named, PaymentState, StaffReport, StaffReportRow } from "../../api/types";
import { useAuth } from "../../auth/AuthContext";
import QrDialog from "../../components/QrDialog";
import { Card, Empty, ErrorBox, Field, Spinner } from "../../components/ui";
import { PAYMENT_LABEL, PaymentPill } from "./ExitCheckoutsPage";

const PAGE = 100;

/** One line per certified field staff member; an officer's name lists the staff that officer signed for. */
export default function ExitPaymentPage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const set = (patch: Record<string, string>) => {
    const n = new URLSearchParams(params);
    for (const [k, v] of Object.entries({ page: "", ...patch })) if (v) n.set(k, v); else n.delete(k);
    setParams(n, { replace: true });
  };
  const [qr, setQr] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState("");
  const page = Number(params.get("page") ?? 0);
  const payment = params.get("payment") || "QUALIFIED";
  const filters = { district_id: params.get("district_id"), region_id: params.get("region_id"), officer_id: params.get("officer"), search: params.get("search"), payment };
  const report = useQuery({ queryKey: ["exit-checkouts", "staff", filters, page], queryFn: () => api.get<StaffReport>(`/exit-checkouts/staff-report${qs({ ...filters, limit: PAGE, offset: page * PAGE })}`), placeholderData: keepPreviousData });
  const districts = useQuery({ queryKey: ["ref", "districts"], queryFn: () => api.get<District[]>("/admin/reference/districts"), staleTime: 300_000 });
  const regions = useQuery({ queryKey: ["ref", "regions"], queryFn: () => api.get<Named[]>("/admin/reference/regions"), staleTime: 300_000 });
  const mine = districts.data?.filter((d) => !user?.district_ids || user.district_ids.includes(d.id)) ?? [];
  const r = report.data;
  const save = async (format: "xlsx" | "pdf") => {
    setBusy(format); setError(null);
    try { await download(`/exit-checkouts/staff-report/export${qs({ ...filters, format })}`, `payment-report.${format}`); } catch (e) { setError(e); } finally { setBusy(""); }
  };
  const master = async (format: "xlsx" | "pdf") => {
    setBusy(`m${format}`); setError(null);
    try { await download(`/exit-checkouts/master-list/export${qs({ district_id: filters.district_id, region_id: filters.region_id, format })}`, `master-payment-list.${format}`); } catch (e) { setError(e); } finally { setBusy(""); }
  };
  // the link carries the filters, so the person who scans it sees the same list (within their own area)
  const link = `${window.location.origin}/dqm/exit/payment${qs({ district_id: filters.district_id, region_id: filters.region_id, officer: filters.officer_id, payment: payment === "QUALIFIED" ? "" : payment })}`;
  const phone = (n: string | null) => n && <a className="text-navy" href={`tel:${n}`}>{n}</a>;
  const officers = (x: StaffReportRow) => x.approvals.map((a) => <div key={a.role} className="py-0.5 md:whitespace-nowrap"><button className="text-navy underline" onClick={() => set({ officer: String(a.signed_by), payment: "ALL", search: "" })}>{a.name}</button><div className="text-slate-500">{a.designation}</div></div>);

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div className="flex items-center gap-3">
          <img src="/census-logo.png" alt="2026 Population and Housing Census" className="h-16 w-16 shrink-0" />
          <div>
            <Link to="/dqm/exit" className="text-sm text-navy">← Field exit protocol</Link>
            <h1 className="text-2xl font-bold">Payment report</h1>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-outline" onClick={() => setQr(true)}><QrCode size={16} /> QR code and link</button>
          <button className="btn-primary" disabled={!!busy} onClick={() => master("pdf")}>{busy === "mpdf" ? "Preparing…" : "Master payment list (PDF)"}</button>
          <button className="btn-primary" disabled={!!busy} onClick={() => master("xlsx")}>{busy === "mxlsx" ? "Preparing…" : "Master payment list (Excel)"}</button>
          <button className="btn-outline" disabled={!!busy} onClick={() => save("pdf")}>{busy === "pdf" ? "Preparing…" : "PDF"}</button>
          <button className="btn-outline" disabled={!!busy} onClick={() => save("xlsx")}>{busy === "xlsx" ? "Preparing…" : "Excel"}</button>
        </div>
      </div>
      {qr && <QrDialog url={link} title="Payment report" subtitle={r?.officer ?? mine.find((d) => String(d.id) === filters.district_id)?.name} opens="report" onClose={() => setQr(false)} />}
      {filters.officer_id && r && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-blue-200 bg-blue-50 p-3 text-sm">
          <span>{r.officer ? <>Field staff certified by <b>{r.officer}</b></> : "No field staff certified by this officer"}</span>
          <button className="text-navy underline" onClick={() => set({ officer: "", payment: "" })}>Show all</button>
        </div>
      )}
      <div className="card mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        {mine.length > 1 && <Field label="Region"><select className="input" value={filters.region_id ?? ""} onChange={(e) => set({ region_id: e.target.value, district_id: "" })}><option value="">All</option>{regions.data?.filter((g) => mine.some((d) => d.region_id === g.id)).map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}</select></Field>}
        {mine.length > 1 && <Field label="District"><select className="input" value={filters.district_id ?? ""} onChange={(e) => set({ district_id: e.target.value })}><option value="">All</option>{mine.filter((d) => !filters.region_id || String(d.region_id) === filters.region_id).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></Field>}
        <Field label="Payment"><select className="input" value={payment} onChange={(e) => set({ payment: e.target.value })}>{(Object.keys(PAYMENT_LABEL) as PaymentState[]).map((k) => <option key={k} value={k}>{PAYMENT_LABEL[k]}{r ? ` (${r.counts[k]})` : ""}</option>)}<option value="ALL">All</option></select></Field>
        <Field label="Search"><input className="input" placeholder="name, PHC code, phone, SA/EA" defaultValue={filters.search ?? ""} onKeyDown={(e) => { if (e.key === "Enter") set({ search: (e.target as HTMLInputElement).value.trim() }); }} onBlur={(e) => { if (e.target.value.trim() !== (filters.search ?? "")) set({ search: e.target.value.trim() }); }} /></Field>
      </div>
      <Card title={r ? `${r.total} field staff · ${r.supervisors} supervisors · ${r.enumerators} enumerators` : "Field staff"}>
        <ErrorBox error={error ?? report.error} />
        {report.isLoading ? <Spinner /> : r?.rows.length ? (
          <>
          <div className="space-y-3 md:hidden">
            {r.rows.map((x) => (
              <div key={`${x.checkout_id}-${x.login_id ?? x.name}-${x.ea_code}`} className="rounded-md border border-slate-200 p-3 text-sm">
                <div className="flex items-start justify-between gap-2"><div><b>{x.name}</b><div className="text-xs text-slate-500">{x.role === "SUPERVISOR" ? "Supervisor" : "Enumerator"} · {x.district}</div></div><PaymentPill state={x.payment} /></div>
                <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1"><span>{x.login_id}</span>{phone(x.phone)}<span>SA {x.sa_code}</span>{x.ea_code && <span>EA {x.ea_code}</span>}</div>
                <div className="mt-2 border-t border-slate-100 pt-2 text-xs">{officers(x)}</div>
                <Link className="mt-2 inline-block text-navy underline" to={`/dqm/exit/${x.checkout_id}`}>Open</Link>
              </div>
            ))}
          </div>
          <div className="hidden overflow-x-auto md:block">
            <table className="table">
              <thead><tr><th>Full name</th><th>PHC code</th><th>Phone number</th><th>District</th><th>SA / EA code</th><th>Payment</th><th>Certified and approved by</th><th></th></tr></thead>
              <tbody>
                {r.rows.map((x) => (
                  <tr key={`${x.checkout_id}-${x.login_id ?? x.name}-${x.ea_code}`}>
                    <td className="font-medium">{x.name}<div className="text-xs text-slate-500">{x.role === "SUPERVISOR" ? "Supervisor" : "Enumerator"}</div></td>
                    <td className="whitespace-nowrap">{x.login_id}</td>
                    <td className="whitespace-nowrap">{phone(x.phone)}</td>
                    <td>{x.district}<div className="text-xs text-slate-500">{x.region}</div></td>
                    <td className="whitespace-nowrap">SA {x.sa_code}{x.ea_code && <div>EA {x.ea_code}</div>}</td>
                    <td><PaymentPill state={x.payment} />{x.approved_at && <div className="mt-1 text-xs text-slate-500">{fmtDate(x.approved_at)}</div>}</td>
                    <td className="text-xs">{officers(x)}</td>
                    <td><Link className="text-navy underline" to={`/dqm/exit/${x.checkout_id}`}>Open</Link></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        ) : !report.error && <Empty text="No field staff yet" />}
        {r && r.total > PAGE && (
          <div className="mt-3 flex items-center gap-3 text-sm">
            <button className="btn-outline" disabled={!page} onClick={() => set({ page: page > 1 ? String(page - 1) : "" })}>Previous</button>
            <span>{page * PAGE + 1}–{Math.min(r.total, (page + 1) * PAGE)} of {r.total}</span>
            <button className="btn-outline" disabled={(page + 1) * PAGE >= r.total} onClick={() => set({ page: String(page + 1) })}>Next</button>
          </div>
        )}
      </Card>
    </div>
  );
}
