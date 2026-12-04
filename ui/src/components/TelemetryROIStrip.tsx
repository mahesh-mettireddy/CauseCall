/**
 * TelemetryROIStrip.tsx
 *
 * Compact, accessible BUILD 2036 telemetry & ROI panel.
 * Calls GET /api/metrics/telemetry and /api/metrics/roi on mount
 * and auto-refreshes every 15 s while visible.
 *
 * Shows human-readable labels only — no raw snake_case exposed to the user.
 */

import React, { useEffect, useState, useCallback } from 'react';
import { Clock, TrendingUp, DollarSign, ShieldCheck, AlertTriangle, Activity } from 'lucide-react';
import { getTelemetry, getRoiMetrics, type TelemetrySummary } from '../api';

interface ROIAggregate {
  total_investigations: number;
  total_time_saved_min: number;
  total_cost_usd: number;
  escalations_prevented: number;
  avg_annualized_hours_per_100: number;
}

function riskColor(risk: string | undefined): string {
  if (risk === 'LOW') return 'text-emerald-400 bg-emerald-950/60 border-emerald-500/30';
  if (risk === 'MEDIUM') return 'text-amber-400 bg-amber-950/60 border-amber-500/30';
  return 'text-rose-400 bg-rose-950/60 border-rose-500/30';
}

function riskIcon(risk: string | undefined) {
  if (risk === 'LOW') return <ShieldCheck className="w-3 h-3" />;
  if (risk === 'MEDIUM') return <Activity className="w-3 h-3" />;
  return <AlertTriangle className="w-3 h-3" />;
}

function fmt(n: number, decimals = 1): string {
  if (!isFinite(n)) return '—';
  return n.toFixed(decimals);
}

export const TelemetryROIStrip: React.FC = () => {
  const [summary, setSummary] = useState<TelemetrySummary | null>(null);
  const [roi, setRoi] = useState<ROIAggregate | null>(null);
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [tel, roiData] = await Promise.all([
        getTelemetry().catch(() => null),
        getRoiMetrics().catch(() => null),
      ]);
      if (tel) setSummary(tel.summary);
      if (roiData) {
        setRoi({
          total_investigations: (roiData.total_investigations as number) ?? 0,
          total_time_saved_min: (roiData.total_time_saved_min as number) ?? 0,
          total_cost_usd: (roiData.total_cost_usd as number) ?? 0,
          escalations_prevented: (roiData.escalations_prevented as number) ?? 0,
          avg_annualized_hours_per_100: (roiData.avg_annualized_hours_saved_per_100_cases as number) ?? 0,
        });
      }
      setLastUpdated(new Date());
    } catch {
      // non-blocking
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const id = window.setInterval(refresh, 15_000);
    return () => window.clearInterval(id);
  }, [refresh]);

  // Derive SLA breach risk from summary avg trust (proxy: escalation %)
  const escalPct = summary?.escalation_pct ?? 0;
  const slaRisk = escalPct >= 50 ? 'LOW' : escalPct >= 20 ? 'MEDIUM' : 'HIGH';

  if (loading) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3 text-xs text-slate-500 animate-pulse">
        Loading telemetry…
      </div>
    );
  }

  const totalInv = roi?.total_investigations ?? summary?.total_investigations ?? 0;
  const timeSavedMin = roi?.total_time_saved_min ?? (summary ? summary.avg_time_saved_min * totalInv : 0);
  const costUsd = roi?.total_cost_usd ?? 0;
  const avgLatencyMs = summary?.avg_latency_ms ?? 0;
  const annualHours = roi?.avg_annualized_hours_per_100 ?? summary?.avg_roi_time_saved_min ?? 0;

  const tiles: Array<{
    icon: React.ReactNode;
    label: string;
    value: string;
    sub?: string;
    accent: string;
  }> = [
    {
      icon: <Activity className="w-4 h-4" />,
      label: 'Investigations',
      value: String(totalInv),
      sub: 'total analysed',
      accent: 'text-teal-400',
    },
    {
      icon: <Clock className="w-4 h-4" />,
      label: 'Time Saved',
      value: `${fmt(timeSavedMin / 60, 1)} h`,
      sub: `${fmt(timeSavedMin, 0)} min total`,
      accent: 'text-sky-400',
    },
    {
      icon: <TrendingUp className="w-4 h-4" />,
      label: 'Annualised Saving',
      value: `${fmt(annualHours, 0)} h`,
      sub: 'per 100 cases/yr',
      accent: 'text-indigo-400',
    },
    {
      icon: <DollarSign className="w-4 h-4" />,
      label: 'AI Cost',
      value: `$${fmt(costUsd, 4)}`,
      sub: `avg ${fmt(avgLatencyMs, 0)} ms`,
      accent: 'text-amber-400',
    },
  ];

  return (
    <section
      aria-label="Telemetry and ROI summary"
      className="rounded-xl border border-slate-800 bg-slate-900/70 shadow-lg backdrop-blur-sm overflow-hidden"
    >
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-2.5 border-b border-slate-800">
        <div className="flex items-center gap-2">
          <span className="p-1 rounded-md bg-teal-950/80">
            <Activity className="w-3.5 h-3.5 text-teal-400" />
          </span>
          <span className="text-xs font-bold text-slate-200 tracking-tight">
            Live Telemetry &amp; ROI — BUILD 2036
          </span>
        </div>
        <div className="flex items-center gap-2">
          {/* SLA Breach Risk badge */}
          <span
            className={`flex items-center gap-1 text-[10px] font-bold px-2 py-0.5 rounded border ${riskColor(slaRisk)}`}
            title="SLA breach risk derived from escalation-prevention rate"
            aria-label={`SLA breach risk: ${slaRisk}`}
          >
            {riskIcon(slaRisk)}
            SLA Risk: {slaRisk}
          </span>
          {lastUpdated && (
            <span className="text-[9px] font-mono text-slate-500" title={lastUpdated.toISOString()}>
              updated {lastUpdated.toLocaleTimeString()}
            </span>
          )}
        </div>
      </div>

      {/* Metric tiles */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-px bg-slate-800/40">
        {tiles.map((t) => (
          <div key={t.label} className="bg-slate-900/80 px-4 py-3 flex flex-col gap-1">
            <div className={`flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider ${t.accent}`}>
              {t.icon}
              {t.label}
            </div>
            <div className="text-xl font-black text-slate-100 leading-none tabular-nums">
              {t.value}
            </div>
            {t.sub && (
              <div className="text-[10px] text-slate-500 leading-tight">{t.sub}</div>
            )}
          </div>
        ))}
      </div>

      {/* Footer note */}
      <div className="px-4 py-1.5 bg-slate-950/50 border-t border-slate-800/60">
        <p className="text-[9px] text-slate-600 font-mono">
          All metrics computed deterministically in <code>engine/telemetry.py</code> — no LLM estimates.
          45 min saved per escalation prevented; 5 min per standard resolution.
          Refreshes every 15 s.
        </p>
      </div>
    </section>
  );
};
