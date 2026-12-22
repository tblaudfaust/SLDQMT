import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtDate, qs } from "../../api/client";
import type { District } from "../../api/types";
import { Card, Empty, ErrorBox, Field, Spinner } from "../../components/ui";

interface SampleRow { id: number; staff_name: string; role: string; team: string | null; staff: number; approved_at: string | null }
interface Sample { ready: number; on_hold: number; staff: number; sample: SampleRow[] }
interface Done { cleared: number; skipped: number; on_hold: number }

/** The National DQM reads a random sample of a district's fully signed check-outs, then clears the sample or the whole district for final payment. */
export default function ExitBulkClearPage() {
  const qc = useQueryClient();
  const [district, setDistrict] = useState("");
  const [percent, setPercent] = useState("10");
  const [draw, setDraw] = useState(0);
  const [done, setDone] = useState<Done | null>(null);
  const districts = useQuery({ queryKey: ["ref", "districts"], queryFn: () => api.get<District[]>("/admin/reference/districts"), staleTime: 300_000 });
  const s = useQuery({ queryKey: ["exit-bulk-sample", district, percent, draw], queryFn: () => api.get<Sample>(`/exit-checkouts/bulk-clear/sample${qs({ district_id: district, percent })}`), enabled: !!district, staleTime: Infinity });
  const clear = useMutation({
    mutationFn: (ids: number[] | null) => api.post<Done>("/exit-checkouts/bulk-clear", { district_id: Number(district), ids }),
    onSuccess: (r) => { setDone(r); qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-summary"] }); setDraw((n) => n + 1); },
  });
  const d = s.data;
  const name = districts.data?.find((x) => String(x.id) === district)?.name ?? "";
  const go = (ids: number[] | null, n: number) => { if (confirm(`Clear ${n} check-out(s) of ${name} for final payment? This is recorded under your name.`)) { setDone(null); clear.mutate(ids); } };

  return (
    <div>
      <div className="mb-4">
        <Link to="/dqm/exit" className="text-sm text-navy">← Field exit protocol</Link>
        <h1 className="text-2xl font-bold">Bulk clearance</h1>
      </div>
      <div className="card mb-4 flex flex-wrap items-end gap-3">
        <Field label="District"><select className="input" value={district} onChange={(e) => { setDistrict(e.target.value); setDone(null); }}><option value="">Select…</option>{districts.data?.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></Field>
        <Field label="Sample"><select className="input" value={percent} onChange={(e) => setPercent(e.target.value)}>{["5", "10", "20", "50"].map((p) => <option key={p} value={p}>{p}%</option>)}</select></Field>
        {district && <button className="btn-outline" onClick={() => setDraw((n) => n + 1)}>Draw another sample</button>}
      </div>
      <ErrorBox error={s.error ?? clear.error} />
      {done && <div role="status" className="mb-4 rounded-md border border-green-200 bg-green-50 p-3 text-sm text-green-800"><b>{done.cleared}</b> check-out(s) cleared for final payment.{done.skipped ? ` ${done.skipped} skipped: no longer ready.` : ""}</div>}
      {!district ? <p className="text-sm text-slate-500">Choose a district.</p> : s.isLoading ? <Spinner /> : d && (
        <Card title={`${name}: ${d.ready} check-out(s) ready · ${d.staff} field staff${d.on_hold ? ` · ${d.on_hold} on hold, not included` : ""}`}>
          {d.sample.length ? (
            <>
              <div className="overflow-x-auto">
                <table className="table">
                  <thead><tr><th>Sample</th><th>Supervisor</th><th>SA</th><th>Staff</th><th>Approved on</th><th></th></tr></thead>
                  <tbody>
                    {d.sample.map((r, i) => (
                      <tr key={r.id}><td>{i + 1}</td><td className="font-medium">{r.staff_name}</td><td>{r.team}</td><td className="tabular-nums">{r.staff}</td><td>{fmtDate(r.approved_at)}</td><td><Link className="text-navy underline" to={`/dqm/exit/${r.id}`} target="_blank">Open</Link></td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="mt-4 flex flex-wrap gap-2 border-t border-slate-100 pt-3">
                <button className="btn-outline" disabled={clear.isPending} onClick={() => go(d.sample.map((r) => r.id), d.sample.length)}>Clear the sample ({d.sample.length})</button>
                <button className="btn-primary" disabled={clear.isPending} onClick={() => go(null, d.ready)}>Clear the entire district ({d.ready})</button>
              </div>
            </>
          ) : <Empty text="No check-out is ready for clearance in this district" />}
        </Card>
      )}
    </div>
  );
}
