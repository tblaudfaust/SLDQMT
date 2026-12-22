import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import clsx from "clsx";
import { ApiError, api, download, fmt, fmtDate } from "../../api/client";
import type { ApprovalRow, Checkout, CheckoutIn, ChecklistRow, ClearanceDecision, District, ExitOptions, EaChecklist, ItemRow, PackRow, Team, TeamEa, TeamStaff } from "../../api/types";
import { useAuth } from "../../auth/AuthContext";
import { TeamPicker } from "../../components/TeamPicker";
import { Card, ErrorBox, Field, Spinner } from "../../components/ui";
import QrDialog from "../../components/QrDialog";
import { CheckoutStatusPill, PaymentPill } from "./ExitCheckoutsPage";

const emptyForm = (): CheckoutIn => ({ district_id: null, team_id: null, staff_name: "", login_id: "", role: "SUPERVISOR", sa_ea_codes: "", checklist: [], ea_checklists: [], enumerator_conduct: "", items: [], supervisor_conduct: "", pack: [], approvals: [] });

export default function ExitCheckoutFormPage() {
  const { id } = useParams();
  const isNew = id === "new";
  const nav = useNavigate();
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const options = useQuery({ queryKey: ["exit-options"], queryFn: () => api.get<ExitOptions>("/exit-checkouts/options") });
  const districts = useQuery({ queryKey: ["ref", "districts"], queryFn: () => api.get<District[]>("/admin/reference/districts"), staleTime: 300_000 });
  const existing = useQuery({ queryKey: ["exit-checkout", id], queryFn: () => api.get<Checkout>(`/exit-checkouts/${id}`), enabled: !isNew });
  const [form, setForm] = useState<CheckoutIn>(emptyForm());
  const teams = useQuery({ queryKey: ["ref", "teams", form.district_id], queryFn: () => api.get<Team[]>(`/admin/reference/teams?district_id=${form.district_id}`), enabled: !!form.district_id, staleTime: 300_000 });
  const eas = useQuery({ queryKey: ["exit-team-eas", form.team_id], queryFn: () => api.get<TeamEa[]>(`/exit-checkouts/teams/${form.team_id}/eas`), enabled: !!form.team_id, staleTime: 300_000 });
  const staff = useQuery({ queryKey: ["exit-team-staff", form.team_id], queryFn: () => api.get<TeamStaff[]>(`/exit-checkouts/teams/${form.team_id}/staff`), enabled: !!form.team_id, staleTime: 300_000 });
  const [openEa, setOpenEa] = useState("");
  const filled = useRef("");  // the name last filled in from the register
  const [error, setError] = useState<unknown>(null);
  const [comment, setComment] = useState("");
  const [qr, setQr] = useState(false);
  const [packed, setPacked] = useState(false);  // the officer's tick before certifying or confirming
  const tick = (
    <div className="mt-3 text-sm">
      <label className="inline-flex cursor-pointer items-center gap-2 font-semibold text-slate-700"><input type="checkbox" checked={packed} onChange={(e) => setPacked(e.target.checked)} /> I confirm</label>
      {packed && <div role="alert" className="mt-2 rounded-md border border-amber-300 bg-amber-50 p-3 font-semibold text-amber-900">Warning: please make sure tablets are packed, labelled by team and no PIN lock on any.</div>}
    </div>
  );
  const [picked, setPicked] = useState<string[] | null>(null);  // staff ticked to be returned; null = those with a No
  const [decision, setDecision] = useState<ClearanceDecision | "">("");
  const [issues, setIssues] = useState("");
  const [deadline, setDeadline] = useState("");
  const [decidedName, setDecidedName] = useState("Director, Data Science Division");

  useEffect(() => {
    if (existing.data) {
      const e = existing.data;
      setForm({ district_id: e.district_id, team_id: e.team_id, staff_name: e.staff_name, login_id: e.login_id, role: e.role, sa_ea_codes: e.sa_ea_codes, checklist: e.checklist, ea_checklists: e.ea_checklists, enumerator_conduct: e.enumerator_conduct, items: e.items, supervisor_conduct: e.supervisor_conduct, pack: e.pack ?? [], approvals: e.approvals });
    }
  }, [existing.data]);
  useEffect(() => {
    if (isNew && user?.role === "DISTRICT_DQM" && user.district_ids?.length === 1) setForm((f) => ({ ...f, district_id: user.district_ids![0] }));
  }, [isNew, user]);

  // only supervisors are checked out; the name and login ID of the team's supervisor come from the staff register.
  // A name typed by hand (not one of the team's staff) is never replaced.
  useEffect(() => {
    if (!isNew || !staff.data) return;
    const person = staff.data.find((p) => p.role === "SUPERVISOR");
    const before = filled.current;
    filled.current = person?.name ?? "";
    setForm((f) => (f.staff_name && f.staff_name !== before ? f : { ...f, staff_name: person?.name ?? "", login_id: person?.login_id ?? "" }));
  }, [isNew, staff.data]);

  const c = existing.data;
  const opts = options.data;
  const deleted = !!c?.deleted_at;
  const editable = (isNew ? !!opts?.can_create : !!opts?.can_edit) && !deleted && (isNew || c?.status === "DRAFT");
  const ro = !editable;
  const left = c?.staff.filter((p) => !p.returned_to) ?? [];
  const held = left.filter((p) => p.has_no);
  const several = !!c?.can_return && left.length > 1;
  const back = left.filter((p) => (picked ? picked.includes(p.key) : !held.length || p.has_no)).map((p) => p.key);  // nobody with a No: the whole team, unless the officer unticks
  const part = several && back.length < left.length;  // the others keep their signatures
  const canSubmit = editable && !!opts?.can_submit;
  const canClear = !!opts?.can_clear && !deleted && c?.status === "NATIONAL_SIGNED";
  const [reason, setReason] = useState("");
  const del = useMutation({ mutationFn: () => api.delete<Checkout>(`/exit-checkouts/${id}`, { reason }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-checkout", id] }); setReason(""); setError(null); }, onError: setError });
  const restore = useMutation({ mutationFn: () => api.post<Checkout>(`/exit-checkouts/${id}/restore`), onSuccess: () => { qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-checkout", id] }); setError(null); }, onError: setError });

  // the tablet pack: the supervisor and the enumerators of the ticked EAs, with what was already filled in
  const packRows = (): PackRow[] => {
    const codes = form.ea_checklists.map((t) => t.code);
    const listed = !editable || !staff.data ? [] : staff.data.filter((p) => p.post && (p.role === "SUPERVISOR" ? form.role === "SUPERVISOR" : !!p.ea_code && codes.includes(p.ea_code)));
    if (!listed.length) return form.pack;
    return listed.map((p) => form.pack.find((x) => x.post === p.post) ?? { post: p.post!, role: p.role, serial: "", no_password: false, returned: false });
  };

  const save = useMutation({
    mutationFn: async (submitAfter: boolean) => {
      const body = { ...form, pack: packRows(), login_id: form.login_id || null, sa_ea_codes: form.sa_ea_codes || null, enumerator_conduct: form.enumerator_conduct || null, supervisor_conduct: form.supervisor_conduct || null };
      const saved = isNew ? await api.post<Checkout>("/exit-checkouts", body) : await api.put<Checkout>(`/exit-checkouts/${id}`, body);
      if (!submitAfter) return saved;
      try {
        return await api.post<Checkout>(`/exit-checkouts/${saved.id}/submit`);
      } catch (e) {
        // the draft is saved even when it cannot be certified yet: carry on with it, not with a second new one
        qc.invalidateQueries({ queryKey: ["exit-checkouts"] });
        if (isNew) nav(`/dqm/exit/${saved.id}`, { replace: true });
        throw e;
      }
    },
    onSuccess: (saved) => { qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-checkout", String(saved.id)] }); setError(null); if (isNew) nav(`/dqm/exit/${saved.id}`, { replace: true }); },
    onError: setError,
  });
  const signed = { onSuccess: () => { qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-checkout", id] }); setComment(""); setPicked(null); setError(null); }, onError: setError };
  const confirmStep = useMutation({ mutationFn: () => api.post<Checkout>(`/exit-checkouts/${id}/confirm`, { comment: comment || null }), ...signed });
  const sendBack = useMutation({ mutationFn: () => api.post<Checkout>(`/exit-checkouts/${id}/return`, { reason: comment, staff: several ? back : null }), ...signed });
  const clear = useMutation({ mutationFn: () => api.post<Checkout>(`/exit-checkouts/${id}/clearance`, { decision, outstanding_issues: issues || null, deadline: deadline || null, decided_name: decidedName || null }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["exit-checkouts"] }); qc.invalidateQueries({ queryKey: ["exit-checkout", id] }); setError(null); }, onError: setError });

  if (!isNew && existing.isLoading) return <Spinner />;
  if (!isNew && existing.error) return <ErrorBox error={existing.error} />;
  if (!opts) return <Spinner />;

  const upd = (patch: Partial<CheckoutIn>) => setForm((f) => ({ ...f, ...patch }));
  const people = (form.team_id && staff.data?.filter((p) => p.role === form.role)) || [];
  const ticked = form.ea_checklists;
  // every EA of the team, plus any EA on this check-out that has since left the frame
  const eaRows: TeamEa[] = [...(eas.data ?? []), ...ticked.filter((t) => eas.data && !eas.data.some((e) => e.code === t.code)).map((t) => ({ code: t.code, name: t.name, enumerator: null }))];
  const byEa = !!form.team_id && (ticked.length > 0 || eaRows.length > 0);
  const current = ticked.find((t) => t.code === openEa) ?? ticked[0];
  const answered = (t: EaChecklist) => opts.checklist.filter(({ n }) => t.checklist.some((r) => r.n === n && r.answer)).length;
  const hasWork = (t: EaChecklist) => t.checklist.some((r) => r.answer || r.remarks);
  const tickEas = (codes: string[]) => {
    const fresh = eaRows.filter((e) => codes.includes(e.code) && !ticked.some((t) => t.code === e.code));
    // a check-out started before EAs were ticked: its answers are the starting point for each EA
    const start = ticked.length ? [] : form.checklist;
    upd({ ea_checklists: [...ticked, ...fresh.map((e) => ({ code: e.code, name: e.name, checklist: start }))].sort((a, b) => a.code.localeCompare(b.code)) });
    if (fresh.length === 1) setOpenEa(fresh[0].code);
  };
  const untickEa = (t: EaChecklist) => {
    if (hasWork(t) && !confirm(`Remove EA ${t.code}? Its answers in section B will be cleared.`)) return;
    const left = ticked.filter((x) => x.code !== t.code);
    upd({ ea_checklists: left, ...(left.length ? {} : { checklist: [], sa_ea_codes: "" }) });
  };
  const changeTeam = (team_id: number | null) => {
    if (ticked.some(hasWork) && !confirm("Change the team? The answers for the ticked EAs will be cleared.")) return;
    upd({ team_id, ...(ticked.length ? { ea_checklists: [], checklist: [], sa_ea_codes: "" } : {}) });
  };
  const rows = byEa && current ? current.checklist : form.checklist;
  const check = (n: number): ChecklistRow => rows.find((r) => r.n === n) ?? { n, answer: null, remarks: "" };
  const setCheck = (n: number, patch: Partial<ChecklistRow>) => {
    const next = [...rows.filter((r) => r.n !== n), { ...check(n), ...patch }].sort((a, b) => a.n - b.n);
    if (byEa && current) upd({ ea_checklists: ticked.map((t) => (t.code === current.code ? { ...t, checklist: next } : t)) });
    else upd({ checklist: next });
  };
  const item = (code: string): ItemRow => form.items.find((r) => r.item === code) ?? { item: code, returned: null, condition: "", clearance: "" };
  const setItem = (code: string, patch: Partial<ItemRow>) => upd({ items: [...form.items.filter((r) => r.item !== code), { ...item(code), ...patch }] });
  const approval = (role: string): ApprovalRow => form.approvals.find((r) => r.role === role) ?? { role, name: "", comment: "", signed_on: null };
  const setApproval = (role: string, patch: Partial<ApprovalRow>) => upd({ approvals: [...form.approvals.filter((r) => r.role !== role), { ...approval(role), ...patch }] });
  const pack = packRows();
  const setPack = (post: string, patch: Partial<PackRow>) => upd({ pack: pack.map((x) => (x.post === post ? { ...x, ...patch } : x)) });
  const noSerial = pack.filter((x) => !x.serial.trim()).map((x) => x.post);  // every tablet needs its serial number
  const packEnumerators = pack.filter((x) => x.role === "ENUMERATOR").length;
  const packTeam = teams.data?.find((t) => t.id === form.team_id);
  const packDistrict = c?.district ?? districts.data?.find((d) => d.id === form.district_id)?.name ?? "";
  const cell = "input px-2 py-1";
  const yesNo = (value: boolean | null | "YES" | "NO", onChange: (v: "YES" | "NO") => void, disabled: boolean) => (
    <div className="flex gap-1">
      {(["YES", "NO"] as const).map((v) => (
        <button key={v} type="button" disabled={disabled} onClick={() => onChange(v)} className={clsx("rounded px-2 py-0.5 text-xs font-semibold border", (value === v || (v === "YES" && value === true) || (v === "NO" && value === false)) ? (v === "YES" ? "bg-green-600 text-white border-green-600" : "bg-red-600 text-white border-red-600") : "bg-white text-slate-600 border-slate-300")}>{v === "YES" ? "Yes" : "No"}</button>
      ))}
    </div>
  );

  return (
    <div className="max-w-6xl">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <Link to="/dqm/exit" className="text-sm text-navy">← Field exit protocol</Link>
          <h1 className="text-2xl font-bold">{isNew ? "New check-out" : `${c?.staff_name} · ${c?.role === "SUPERVISOR" ? "Supervisor" : "Enumerator"} · ${c?.district}`} {c && <CheckoutStatusPill status={c.status} decision={c.decision} />} {c?.payment && c.payment !== "IN_CERTIFICATION" && <PaymentPill state={c.payment} />}</h1>
          <p className="text-sm text-slate-500">Data Quality Manager check-out form for supervisors and enumerators.</p>
        </div>
        {!isNew && <div className="flex gap-2"><button className="btn-outline" onClick={() => setQr(true)}>QR code</button><button className="btn-outline" onClick={() => download(`/exit-checkouts/${id}/export?format=pdf`, "checkout.pdf")}>PDF</button><button className="btn-outline" onClick={() => download(`/exit-checkouts/${id}/export?format=xlsx`, "checkout.xlsx")}>Excel</button></div>}
      </div>
      {qr && c && <QrDialog url={`${window.location.origin}/dqm/exit/${c.id}`} title={`Check-out: ${c.staff_name}`} subtitle={c.district} opens="report" onClose={() => setQr(false)} />}
      <ErrorBox error={error instanceof ApiError ? error.message : error} />
      {deleted && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">
          <span><strong>Deleted</strong> {fmt(c!.deleted_at)}: {c!.delete_reason}. Excluded from the summaries.</span>
          {opts.can_delete && <button className="btn-outline" disabled={restore.isPending} onClick={() => restore.mutate()}>Restore</button>}
        </div>
      )}

      <Card title="A. Field staff details" className="mb-4">
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <TeamPicker label="Team (supervisory area)" teams={teams.data ?? []} value={form.team_id} disabled={ro || !form.district_id} onChange={changeTeam} />
          <Field label="Login ID"><input className="input" disabled={ro} value={form.login_id ?? ""} onChange={(e) => upd({ login_id: e.target.value })} /></Field>
          <Field label="Role"><select className="input" disabled={ro} value={form.role} onChange={(e) => upd({ role: e.target.value as CheckoutIn["role"] })}>{c?.role === "ENUMERATOR" && <option value="ENUMERATOR">Enumerator</option>}<option value="SUPERVISOR">Supervisor</option></select></Field>
          <Field label="District">
            <select className="input" disabled={ro || !isNew || (user?.role === "DISTRICT_DQM" && (user.district_ids?.length ?? 0) <= 1)} value={form.district_id ?? ""} onChange={(e) => upd({ district_id: e.target.value ? Number(e.target.value) : null, team_id: null, ...(ticked.length ? { ea_checklists: [], checklist: [], sa_ea_codes: "" } : {}) })}>
              <option value="">Select…</option>
              {districts.data?.filter((d) => !user?.district_ids || user.district_ids.includes(d.id)).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select>
          </Field>
          <Field label={form.role === "ENUMERATOR" ? "Name of enumerator" : "Name of supervisor"}><input className="input" list="team-staff" disabled={ro} value={form.staff_name} onChange={(e) => {
            const person = people.find((p) => p.name === e.target.value);
            upd({ staff_name: e.target.value, ...(person ? { login_id: person.login_id ?? "" } : {}) });
          }} /><datalist id="team-staff">{people.map((p, i) => <option key={i} value={p.name}>{[p.ea_code, p.login_id].filter(Boolean).join(" · ")}</option>)}</datalist></Field>
          {packTeam?.field_monitor && (
            <Field label="Field monitor"><div className="input bg-slate-50">{[packTeam.field_monitor, packTeam.field_monitor_phone].filter(Boolean).join(" · ")}</div></Field>
          )}
          {form.team_id && <OpenIncidentsWarning teamId={form.team_id} />}
          {byEa ? (
            <div className="col-span-2 md:col-span-4">
              <div className="mb-1 flex items-center gap-3">
                <span className="text-xs font-semibold text-slate-600">Enumerators Names and EA code(s) · {ticked.length} of {eaRows.length} ticked</span>
                {!ro && ticked.length < eaRows.length && <button type="button" className="text-xs text-navy" onClick={() => tickEas(eaRows.map((e) => e.code))}>Tick all</button>}
              </div>
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {eaRows.map((e) => {
                  const t = ticked.find((x) => x.code === e.code);
                  return (
                    <label key={e.code} className={clsx("flex items-start gap-2 rounded-md border p-2 text-sm", t ? "border-navy bg-navy-light" : "border-slate-200 bg-white", !ro && "cursor-pointer")}>
                      <input type="checkbox" className="mt-1" disabled={ro} checked={!!t} onChange={() => (t ? untickEa(t) : tickEas([e.code]))} />
                      <span><b>{e.code}</b> {e.name}{staff.data?.filter((p) => p.ea_code === e.code).map((p, i) => <span key={i} className="block text-xs text-slate-500">{[p.name, p.login_id].filter(Boolean).join(" · ")}</span>)}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="md:col-span-3"><Field label="Enumerators Names and EA code(s)"><input className="input" disabled={ro} value={form.sa_ea_codes ?? ""} onChange={(e) => upd({ sa_ea_codes: e.target.value })} /></Field></div>
          )}
          {eas.error && <div className="col-span-2 md:col-span-4"><ErrorBox error={eas.error} /></div>}
        </div>
      </Card>

      <Card title="B. Workload completion and data validation" className="mb-4">
        {byEa && ticked.length > 0 && (
          <div className="mb-3 flex flex-wrap gap-2">
            {ticked.map((t) => (
              <button key={t.code} type="button" onClick={() => setOpenEa(t.code)} className={clsx("rounded-md border px-3 py-1.5 text-sm font-semibold", t.code === current?.code ? "border-navy bg-navy text-white" : "border-slate-300 bg-white text-slate-700")}>
                EA {t.code} <span className={clsx("ml-1 text-xs", t.code !== current?.code && (answered(t) === opts.checklist.length ? "text-green-700" : "text-amber-800"))}>{answered(t)}/{opts.checklist.length}</span>
              </button>
            ))}
          </div>
        )}
        {byEa && current && <p className="mb-2 text-sm"><b>EA {current.code}</b> {current.name}</p>}
        {byEa && !current && !form.checklist.length ? <p className="text-sm text-slate-500">Tick the EA code(s) in section A.</p> : (
        <table className="table">
          <thead><tr><th className="w-8">#</th><th>Clearance requirement</th><th className="w-28">Yes / No</th><th>Remarks</th></tr></thead>
          <tbody>
            {opts.checklist.map(({ n, text }) => (
              <tr key={n}>
                <td>{n}</td><td>{text}</td>
                <td>{yesNo(check(n).answer, (v) => setCheck(n, { answer: v }), ro)}</td>
                <td><input className={cell} disabled={ro} value={check(n).remarks} onChange={(e) => setCheck(n, { remarks: e.target.value })} /></td>
              </tr>
            ))}
          </tbody>
        </table>
        )}
        {/* no longer asked (item 12 covers it per EA); shown only where an earlier check-out has one */}
        {c?.enumerator_conduct && <div className="mt-3"><Field label="Comment on the integrity, conduct and attitude of the enumerator"><textarea className="input" rows={2} disabled={ro} value={form.enumerator_conduct ?? ""} onChange={(e) => upd({ enumerator_conduct: e.target.value })} /></Field></div>}
      </Card>

      <Card title="C. Supervisor final sync and retrieval of tablet and accessories" className="mb-4">
        <p className="mb-3 text-sm text-slate-600"><strong>Certification.</strong> The assigned workload has been completed in accordance with census methodology; all data-quality issues are resolved; final synchronisation is confirmed; and all census property has been returned.</p>
        <table className="table">
          <thead><tr><th>Item issued</th><th className="w-28">Returned</th><th>Condition / remarks</th><th>Final clearance status</th></tr></thead>
          <tbody>
            {opts.items.map(({ code, text }) => (
              <tr key={code}>
                <td>{text}</td>
                <td>{yesNo(item(code).returned, (v) => setItem(code, { returned: v === "YES" }), ro)}</td>
                <td><input className={cell} disabled={ro} value={item(code).condition} onChange={(e) => setItem(code, { condition: e.target.value })} /></td>
                <td><input className={cell} disabled={ro} value={item(code).clearance} onChange={(e) => setItem(code, { clearance: e.target.value })} /></td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mt-3"><Field label="Comment on the integrity, conduct and attitude of the supervisor"><textarea className="input" rows={2} disabled={ro} value={form.supervisor_conduct ?? ""} onChange={(e) => upd({ supervisor_conduct: e.target.value })} /></Field></div>
      </Card>

      {!!c?.staff.length && (
        <Card title={`Field staff in this certification (${c.staff.length})`} className="mb-4">
          <div className="overflow-x-auto">
            <table className="table">
              <thead><tr>{several && <th className="w-16">Return</th>}<th>Full name</th><th>Role</th><th>PHC code</th><th>Phone number</th><th>SA / EA code</th><th>Payment</th></tr></thead>
              <tbody>{c.staff.map((p, i) => (
                <tr key={i}>{several && <td>{!p.returned_to && <input type="checkbox" aria-label={`Return ${p.name}`} checked={back.includes(p.key)} onChange={(e) => setPicked(e.target.checked ? [...back, p.key] : back.filter((k) => k !== p.key))} />}</td>}<td className="font-medium">{p.name}</td><td>{p.role === "SUPERVISOR" ? "Supervisor" : "Enumerator"}</td><td className="whitespace-nowrap">{p.login_id}</td><td className="whitespace-nowrap">{p.phone}</td><td>{p.ea_code ?? c.team?.split(" ")[0]}</td><td>{p.returned_to && p.payment !== "QUALIFIED" ? (can("exit_checkouts.view") ? <Link className="font-semibold text-red-700 underline" to={`/dqm/exit/${p.returned_to}`}>Returned for correction</Link> : <span className="font-semibold text-red-700">Returned for correction</span>) : p.has_no && c.status === "SUBMITTED" ? <span className="font-semibold text-red-700">"No" in checklist</span> : p.payment && <PaymentPill state={p.payment} />}</td></tr>
              ))}</tbody>
            </table>
          </div>
        </Card>
      )}

      <Card title="Certification and approval" className="mb-4">
        {c?.return_reason && <div className="mb-3 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800"><b>Returned for correction</b> by {c.returned_name} {fmt(c.returned_at)}: {c.return_reason}{c.split_from && <> · <Link className="underline" to={`/dqm/exit/${c.split_from}`}>Team check-out</Link></>}</div>}
        {pack.length > 0 && (
          <div className="mb-4 overflow-hidden rounded-md border border-slate-300">
            <div className="bg-navy px-3 py-2 text-center text-lg font-bold tracking-wide text-white">{pack[0].role === "SUPERVISOR" ? "SUPERVISOR" : "ENUMERATOR"} ID&nbsp;&nbsp;{pack[0].post}</div>
            <div className="px-3 pt-2 text-sm font-bold uppercase text-slate-900"><span className="mr-6">District: {packDistrict}</span>{packTeam?.chiefdom && <span className="mr-6">Chiefdom: {packTeam.chiefdom}</span>}<span className="normal-case">SA PACK: {pack.length - packEnumerators} supervisor + {packEnumerators} enumerators</span></div>
            <div className="px-3 pb-2 text-sm uppercase text-slate-700"><span className="mr-6">Tablets in pack: {pack.length}</span><span className="mr-6">Power banks: {pack.length}</span><span>Chargers: {pack.length}</span></div>
            <div className="overflow-x-auto px-3 pb-3">
              <table className="w-full border-collapse text-sm">
                <thead><tr className="bg-sky-100 text-center">{["Pos.", "Role", "Supervisor / Enumerator ID", "Serial No.", "No password", "Returned"].map((h) => <th key={h} className="border border-slate-700 px-2 py-1.5 font-bold">{h}</th>)}</tr></thead>
                <tbody>
                  {pack.map((x, i) => {
                    const support = x.role === "ENUMERATOR" && !x.post.endsWith("01");
                    return (
                      <tr key={x.post} className={clsx("text-center", support && "bg-amber-100")}>
                        <td className="border border-slate-700 px-2 py-1">{i + 1}</td>
                        <td className="border border-slate-700 px-2 py-1">{x.role === "SUPERVISOR" ? "Supervisor" : support ? "Support enum." : "Enumerator"}</td>
                        <td className="border border-slate-700 px-2 py-1 font-mono font-bold text-red-700">{x.post}</td>
                        <td className="border border-slate-700 px-2 py-1"><input aria-label={`Serial No. ${x.post}`} className={clsx(cell, !x.serial.trim() && "border-red-500")} disabled={ro} value={x.serial} maxLength={64} onChange={(e) => setPack(x.post, { serial: e.target.value })} /></td>
                        <td className="border border-slate-700 px-2 py-1"><input type="checkbox" aria-label={`No password ${x.post}`} className="h-4 w-4" disabled={ro} checked={x.no_password} onChange={(e) => setPack(x.post, { no_password: e.target.checked })} /></td>
                        <td className="border border-slate-700 px-2 py-1"><input type="checkbox" aria-label={`Returned ${x.post}`} className="h-4 w-4" disabled={ro} checked={x.returned} onChange={(e) => setPack(x.post, { returned: e.target.checked })} /></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
        <table className="table">
          <thead><tr><th>Role</th><th>Name</th><th>Comment</th><th className="w-40">Signed on</th></tr></thead>
          <tbody>
            {[...opts.approvals, ...opts.old_approvals.filter(({ role }) => approval(role).name)].map(({ role, text }, i) => {
              const a = approval(role);
              const mine = canSubmit && role === "ZONAL_DQM";
              return (
                <tr key={role} className={clsx(c?.waiting_for.includes(role) && "bg-amber-50")}>
                  <td>{i < opts.approvals.length ? `${i + 1}. ` : ""}{text}</td>
                  <td>{a.name && a.signed_by ? <Link className="font-medium text-navy underline" to={`/dqm/exit/payment?officer=${a.signed_by}&payment=ALL`}>{a.name}<div className="text-xs font-normal text-slate-500">{a.designation}</div></Link> : a.name || (mine ? <span className="text-slate-500">{user?.full_name}</span> : c?.waiting_for.includes(role) ? <span className="text-amber-800">Waiting</span> : "")}</td>
                  <td>{mine ? <input aria-label={`${text}: comment`} className={cell} value={a.comment} onChange={(e) => setApproval(role, { comment: e.target.value })} /> : a.comment}</td>
                  <td className="whitespace-nowrap">{a.signed_by || c?.status !== "DRAFT" ? fmtDate(a.signed_on) : ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {((editable && canSubmit) || c?.can_confirm) && tick}
        {editable && (
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button className="btn-outline" disabled={save.isPending} onClick={() => save.mutate(false)}>{isNew ? "Save draft" : "Save"}</button>
            {canSubmit && <button className="btn-primary" disabled={save.isPending || !packed || noSerial.length > 0} title={noSerial.length ? `Serial No. missing: ${noSerial.join(", ")}` : undefined} onClick={() => save.mutate(true)}>Save and certify (submit)</button>}
          </div>
        )}
        {(c?.can_confirm || c?.can_return) && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
            <input aria-label="Comment" className="input md:w-96" placeholder={c.can_confirm ? "Comment (required to return)" : "What must be corrected"} value={comment} onChange={(e) => setComment(e.target.value)} />
            {c.can_confirm && <button className="btn-primary" disabled={confirmStep.isPending || held.length > 0 || !packed || noSerial.length > 0} title={held.length ? `"No" in checklist: ${held.map((p) => p.name).join(", ")}` : noSerial.length ? `Serial No. missing: ${noSerial.join(", ")}` : undefined} onClick={() => confirmStep.mutate()}>Confirm and validate</button>}
            {c.can_return && <button className="btn-outline text-red-700" disabled={!comment.trim() || (several && !back.length) || sendBack.isPending} title={!comment.trim() ? "Type the comment first" : several && !back.length ? "Tick the staff to return" : undefined} onClick={() => { if (confirm(part ? `Return for correction: ${left.filter((p) => back.includes(p.key)).map((p) => p.name).join(", ")}?` : "Return this check-out for correction? All signatures are removed and it must be certified again.")) sendBack.mutate(); }}>Return for correction{several ? ` (${back.length})` : ""}</button>}
          </div>
        )}
        <div className="mt-4 border-t border-slate-100 pt-3 text-sm">
          <div className="mb-1 font-semibold text-slate-700">Approval reports sent to</div>
          <ul className="space-y-1">{(c?.recipients ?? opts.recipients.map((title) => ({ title, people: [] as string[] }))).map((x) => <li key={x.title}>{x.title}{x.people.length > 0 && <b>: {x.people.join(", ")}</b>} {c?.approved_at && <span className="text-green-700">· sent {fmt(c.approved_at)}</span>}</li>)}</ul>
        </div>
      </Card>

      <Card title="D. Clearance: decision and approval by Director, Data Science Division" className="mb-4">
        {c?.decision ? (
          <div className="text-sm">
            <div className="mb-1"><CheckoutStatusPill status="CLEARED" decision={c.decision} /> <span className="ml-2">{opts.decisions[c.decision]}</span></div>
            {c.outstanding_issues && <div><span className="text-slate-500">Outstanding issues or conditions:</span> {c.outstanding_issues}</div>}
            {c.deadline && <div><span className="text-slate-500">Deadline:</span> {fmtDate(c.deadline)}</div>}
            <div><span className="text-slate-500">Decided by:</span> {c.decided_name}, recorded {fmt(c.decided_at)}</div>
          </div>
        ) : canClear ? (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <Field label="Decision">
              <select className="input" value={decision} onChange={(e) => setDecision(e.target.value as ClearanceDecision)}>
                <option value="">Select…</option>
                {Object.entries(opts.decisions).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </Field>
            <Field label="Decided by"><input className="input" value={decidedName} onChange={(e) => setDecidedName(e.target.value)} /></Field>
            <Field label="Outstanding issues or conditions"><textarea className="input" rows={2} value={issues} onChange={(e) => setIssues(e.target.value)} /></Field>
            <Field label="Deadline for resolving outstanding issues"><input type="date" className="input" value={deadline} onChange={(e) => setDeadline(e.target.value)} /></Field>
            <div className="md:col-span-2"><button className="btn-primary" disabled={!decision || clear.isPending} onClick={() => clear.mutate()}>Record clearance decision</button></div>
          </div>
        ) : (
          <p className="text-sm text-slate-500">{c?.status === "DRAFT" || isNew ? "Recorded by National DQM after every step above is signed." : c?.status === "SUBMITTED" ? "Recorded by National DQM after every step above is signed." : "Awaiting the Director's decision, recorded by National DQM."}</p>
        )}
      </Card>
      {!isNew && opts.can_delete && !deleted && (
        <Card title="Delete this check-out" className="mb-4">
          <p className="mb-2 text-sm text-slate-600">The check-out is hidden from lists and summaries but kept for the audit trail and can be restored. The deletion and its reason are recorded in the audit log.</p>
          <div className="flex flex-wrap gap-2">
            <input className="input md:w-96" placeholder="Reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} />
            <button className="btn-outline text-red-700" disabled={!reason.trim() || del.isPending} onClick={() => { if (confirm(`Delete the check-out for ${c?.staff_name}?`)) del.mutate(); }}>Delete</button>
          </div>
        </Card>
      )}
    </div>
  );
}

/** Open incidents of the team: shown as a warning on the checkout, never a block (the user's decision). */
function OpenIncidentsWarning({ teamId }: { teamId: number }) {
  const { can } = useAuth();
  const q = useQuery({ queryKey: ["incidents", "open-for-team", teamId], queryFn: () => api.get<{ number: string; severity_label: string; title: string; status_label: string }[]>(`/incidents/open-for-team/${teamId}`), enabled: can("incidents.view") });
  if (!q.data?.length) return null;
  return (
    <div className="md:col-span-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
      <b>Warning:</b> this team has {q.data.length} open incident(s) in the Census Incident Log: {q.data.map((x) => `${x.number} (${x.severity_label}, ${x.status_label}) ${x.title}`).join("; ")}. Clearance is not blocked.
    </div>
  );
}
