import clsx from "clsx";
import { ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { Team } from "../api/types";

const text = (t: Team) => `${t.code} ${t.name}`;

/** Teams whose SA code or name contains what was typed, codes that start with it first. The staff register
 * writes an SA as 12 digits (chiefdom 5, section 2, SA 3, then 00); the team code leaves the section out. */
export function findTeams(teams: Team[], typed: string): Team[] {
  const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return teams;
  const long = words.length === 1 && /^\d{10}00$/.test(words[0]) ? words[0].slice(0, 5) + words[0].slice(7, 10) : null;
  const hits = teams.filter((t) => t.code === long || words.every((w) => text(t).toLowerCase().includes(w)));
  return [...hits.filter((t) => t.code.startsWith(words[0])), ...hits.filter((t) => !t.code.startsWith(words[0]))];
}

export function TeamPicker({ label, teams, value, disabled, onChange }: { label: string; teams: Team[]; value: number | null; disabled?: boolean; onChange: (id: number | null) => void }) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const [typed, setTyped] = useState<string | null>(null); // null: closed, or opened without typing yet
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState(0);
  const chosen = teams.find((t) => t.id === value);
  const found = findTeams(teams, typed ?? "");
  const options: (Team | null)[] = typed?.trim() ? found : [null, ...found];

  useEffect(() => {
    if (open) list.current?.children[at]?.scrollIntoView({ block: "nearest" });
  }, [open, at]);

  const show = () => {
    if (open || disabled) return;
    setOpen(true);
    setTyped(null);
    setAt(chosen ? teams.indexOf(chosen) + 1 : 0);
    input.current?.select();
  };
  const close = () => { setOpen(false); setTyped(null); };
  const pick = (t: Team | null) => {
    close();
    if ((t?.id ?? null) !== value) onChange(t?.id ?? null);
  };

  return (
    <div className="relative text-sm">
      <label htmlFor={id} className="mb-1 block text-xs font-medium text-slate-600">{label}</label>
      <input
        ref={input} id={id} className="input pr-8" role="combobox" aria-expanded={open} aria-controls={`${id}-list`} aria-autocomplete="list"
        aria-activedescendant={open && options.length ? `${id}-${at}` : undefined} autoComplete="off" disabled={disabled}
        placeholder={disabled ? "" : "Search by SA code"} title={chosen && text(chosen)} value={typed ?? (chosen ? text(chosen) : "")}
        onFocus={show} onClick={show} onBlur={close}
        onChange={(e) => { setOpen(true); setTyped(e.target.value); setAt(0); }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            if (!open) show();
            else setAt(Math.max(0, Math.min(options.length - 1, at + (e.key === "ArrowDown" ? 1 : -1))));
          } else if (e.key === "Enter" && open) {
            e.preventDefault();
            if (options.length) pick(options[at]);
          } else if (e.key === "Escape") close();
        }}
      />
      <ChevronDown aria-hidden size={16} className="pointer-events-none absolute bottom-[11px] right-2.5" />
      {open && (
        // the mouse must not take the focus from the box, or the list closes before the click lands
        <ul ref={list} id={`${id}-list`} role="listbox" onMouseDown={(e) => e.preventDefault()} className="absolute left-0 top-full z-20 mt-1 max-h-72 w-full min-w-[20rem] max-w-[calc(100vw-3rem)] overflow-auto rounded-md border border-slate-300 bg-white py-1 shadow-lg">
          {options.map((t, i) => (
            <li key={t?.id ?? 0} id={`${id}-${i}`} role="option" aria-selected={(t?.id ?? null) === value} onClick={() => pick(t)} onMouseMove={() => at !== i && setAt(i)} className={clsx("cursor-pointer px-3 py-1.5", i === at && "bg-navy-light", (t?.id ?? null) === value && "font-semibold")}>
              {t ? <><b>{t.code}</b> {t.name}</> : "Not specified"}
            </li>
          ))}
          {!options.length && <li className="px-3 py-1.5 text-slate-500">No team found</li>}
        </ul>
      )}
    </div>
  );
}
