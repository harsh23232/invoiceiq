import { useQuery } from '@tanstack/react-query'
import { Activity, BookOpenCheck, Building2, ChevronRight, ClipboardList, FileText, FlaskConical,
  LayoutDashboard, Menu, Workflow, PanelLeftClose, PanelLeftOpen, ScrollText, Server, ShoppingCart, Upload, X,
  type LucideIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { cn } from '@/lib/format'
import { Button } from './ui/primitives'
import { Tip } from './ui/overlay'

interface NavItem { to: string; label: string; icon: LucideIcon; end?: boolean; badge?: 'reviews' }
const NAV: { section: string; items: NavItem[] }[] = [
  { section: 'Workspace', items: [
    { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
    { to: '/how-it-works', label: 'How It Works', icon: Workflow },
    { to: '/process', label: 'Process Invoice', icon: Upload },
    { to: '/runs', label: 'Processing Runs', icon: Activity },
    { to: '/invoices', label: 'Invoice History', icon: FileText },
    { to: '/reviews', label: 'Review Queue', icon: ClipboardList, badge: 'reviews' },
  ] },
  { section: 'Procurement', items: [
    { to: '/purchase-orders', label: 'Purchase Orders', icon: ShoppingCart },
    { to: '/vendors', label: 'Vendors', icon: Building2 },
  ] },
  { section: 'Governance', items: [
    { to: '/policy', label: 'Business Policy', icon: BookOpenCheck },
    { to: '/audit', label: 'Audit Trail', icon: ScrollText },
    { to: '/evaluation', label: 'Evaluation', icon: FlaskConical },
  ] },
  { section: 'System', items: [{ to: '/system', label: 'System Status', icon: Server }] },
]

const CRUMB: Record<string, string> = {
  process: 'Process Invoice', runs: 'Processing Runs', invoices: 'Invoice History', reviews: 'Review Queue',
  'purchase-orders': 'Purchase Orders', vendors: 'Vendors', policy: 'Business Policy', audit: 'Audit Trail',
  evaluation: 'Evaluation', system: 'System Status', report: 'Decision report', 'how-it-works': 'How It Works',
}

function usePendingReviews() {
  return useQuery({ queryKey: ['reviews', 'pending-count'], queryFn: () => api.reviews({ status: 'ACTIVE', limit: 1 }),
    refetchInterval: 30_000, select: (p) => p.total })
}

function Logo({ collapsed }: { collapsed?: boolean }) {
  return (
    <Link to="/" className="flex items-center gap-2.5 px-1" aria-label="InvoiceIQ overview">
      <svg viewBox="0 0 32 32" className="h-8 w-8 shrink-0" aria-hidden>
        <rect width="32" height="32" rx="7" fill="#1b3263" />
        <path d="M10 8h12v16l-3-2-3 2-3-2-3 2z" fill="none" stroke="#fff" strokeWidth="2" strokeLinejoin="round" />
        <path d="M13 14l2 2 4-4" fill="none" stroke="#34d399" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {!collapsed && (
        <span className="leading-tight">
          <span className="block text-[15px] font-semibold tracking-tight text-white">InvoiceIQ</span>
          <span className="block text-[11px] text-slate-400">Intelligent Accounts Payable</span>
        </span>
      )}
    </Link>
  )
}

function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const pending = usePendingReviews()
  return (
    <nav aria-label="Main" className="flex h-full flex-col gap-4 overflow-y-auto px-2.5 py-4 scrollbar-thin">
      <Logo collapsed={collapsed} />
      {NAV.map((group) => (
        <div key={group.section}>
          {!collapsed && <p className="mb-1 px-2.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-slate-500">{group.section}</p>}
          <ul className="space-y-0.5">
            {group.items.map((item) => {
              const count = item.badge === 'reviews' ? pending.data : undefined
              const link = (
                <NavLink to={item.to} end={item.end} onClick={onNavigate}
                  className={({ isActive }) => cn('group flex h-9 items-center gap-2.5 rounded-md px-2.5 text-[13px] font-medium transition-colors',
                    isActive ? 'bg-white/10 text-white' : 'text-slate-300 hover:bg-white/5 hover:text-white', collapsed && 'justify-center px-0')}>
                  {({ isActive }) => (
                    <>
                      <item.icon className={cn('h-4 w-4 shrink-0', isActive ? 'text-emerald-300' : 'text-slate-400 group-hover:text-slate-200')} aria-hidden />
                      {!collapsed && <span className="flex-1 truncate">{item.label}</span>}
                      {!collapsed && count !== undefined && count > 0 && (
                        <span className="num rounded bg-amber-400/90 px-1.5 text-[11px] font-semibold text-slate-900" aria-label={`${count} pending reviews`}>{count}</span>
                      )}
                      {collapsed && <span className="sr-only">{item.label}</span>}
                    </>
                  )}
                </NavLink>
              )
              return <li key={item.to}>{collapsed ? <Tip content={item.label + (count ? ` (${count})` : '')}>{link}</Tip> : link}</li>
            })}
          </ul>
        </div>
      ))}
      {!collapsed && (
        <div className="mt-auto rounded-md border border-white/10 px-2.5 py-2 text-[11px] leading-snug text-slate-400">
          Demonstration workspace · single local operator · no sign-in
        </div>
      )}
    </nav>
  )
}

function HealthIndicator() {
  const { data, isError, isLoading } = useQuery({ queryKey: ['health'], queryFn: ({ signal }) => api.health(signal),
    refetchInterval: 30_000, retry: 0 })
  const ok = data?.status === 'ok'
  const label = isLoading ? 'Checking backend…' : isError ? 'Backend unreachable' : ok ? 'Backend online' : 'Backend degraded'
  return (
    <Link to="/system" className="hidden items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted hover:bg-slate-100 md:flex" aria-label={label}>
      <span className={cn('h-2 w-2 rounded-full', isLoading ? 'bg-slate-300' : isError ? 'bg-reject' : ok ? 'bg-approve' : 'bg-hold')} aria-hidden />
      {label}{data?.policy && <span className="text-subtle">· policy v{data.policy.version}</span>}
    </Link>
  )
}

function Breadcrumbs() {
  const { pathname } = useLocation()
  const parts = pathname.split('/').filter(Boolean)
  const crumbs: { to: string; label: string }[] = [{ to: '/', label: 'Overview' }]
  parts.forEach((p, i) => crumbs.push({ to: '/' + parts.slice(0, i + 1).join('/'), label: CRUMB[p] ?? decodeURIComponent(p) }))
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex min-w-0 items-center gap-1 text-[13px] text-muted">
        {crumbs.map((c, i) => (
          <li key={c.to} className="flex min-w-0 items-center gap-1">
            {i > 0 && <ChevronRight className="h-3.5 w-3.5 shrink-0 text-subtle" aria-hidden />}
            {i === crumbs.length - 1
              ? <span aria-current="page" className="truncate font-medium text-ink">{c.label.length > 24 ? `${c.label.slice(0, 12)}…` : c.label}</span>
              : <Link to={c.to} className="truncate hover:text-ink">{c.label}</Link>}
          </li>
        ))}
      </ol>
    </nav>
  )
}

export function AppShell() {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('iq.sidebar') === 'collapsed')
  const [mobileOpen, setMobileOpen] = useState(false)
  const navigate = useNavigate()
  const { pathname } = useLocation()
  useEffect(() => localStorage.setItem('iq.sidebar', collapsed ? 'collapsed' : 'open'), [collapsed])
  useEffect(() => setMobileOpen(false), [pathname])
  return (
    <div className="flex min-h-screen">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-white focus:px-3 focus:py-2">Skip to content</a>
      <aside className={cn('fixed inset-y-0 left-0 z-30 hidden bg-brand-900 transition-[width] lg:block', collapsed ? 'w-16' : 'w-60')}>
        <Sidebar collapsed={collapsed} />
      </aside>
      {mobileOpen && (
        <div className="fixed inset-0 z-40 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <div className="absolute inset-0 bg-slate-900/50" onClick={() => setMobileOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-64 bg-brand-900 shadow-pop">
            <button className="absolute right-2 top-3 rounded p-1.5 text-slate-300 hover:bg-white/10" onClick={() => setMobileOpen(false)} aria-label="Close navigation">
              <X className="h-4 w-4" />
            </button>
            <Sidebar collapsed={false} onNavigate={() => setMobileOpen(false)} />
          </aside>
        </div>
      )}
      <div className={cn('flex min-w-0 flex-1 flex-col transition-[padding]', collapsed ? 'lg:pl-16' : 'lg:pl-60')}>
        <header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-line bg-white/95 px-4 backdrop-blur supports-[backdrop-filter]:bg-white/85 lg:px-6">
          <Button variant="ghost" size="icon" className="lg:hidden" onClick={() => setMobileOpen(true)} aria-label="Open navigation">
            <Menu className="h-4 w-4" />
          </Button>
          <Button variant="ghost" size="icon" className="hidden lg:inline-flex" onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}>
            {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
          </Button>
          <Breadcrumbs />
          <div className="ml-auto flex items-center gap-2">
            <HealthIndicator />
            <span className="hidden rounded border border-hold/30 bg-hold-bg px-1.5 py-0.5 text-[11px] font-medium text-hold sm:inline">Demo workspace</span>
            <Button variant="primary" size="sm" icon={<Upload className="h-3.5 w-3.5" />} onClick={() => navigate('/process')}>
              <span className="hidden sm:inline">Process invoice</span><span className="sm:hidden">Process</span>
            </Button>
          </div>
        </header>
        <main id="main" className="mx-auto w-full max-w-[1480px] flex-1 px-4 py-5 lg:px-6">
          <Outlet />
        </main>
        <footer className="border-t border-line px-6 py-3 text-[11px] text-subtle">
          InvoiceIQ · Intelligent Accounts Payable Automation · decisions are deterministic and policy-driven; approval means
          eligibility for the payment workflow, not payment.
        </footer>
      </div>
    </div>
  )
}
