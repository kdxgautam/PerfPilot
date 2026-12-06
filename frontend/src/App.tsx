import { useEffect } from 'react'
import { Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router'
import { Activity } from 'lucide-react'
import { Evaluation } from './pages/Evaluation'
import { InvestigationPage } from './pages/Investigation'
import { Investigations } from './pages/Investigations'
import { Overview } from './pages/Overview'
import { Safety } from './pages/Safety'

const NAV = [
  { to: '/', label: 'Overview', end: true },
  { to: '/investigations', label: 'Investigations' },
  { to: '/evaluation', label: 'Evaluation' },
  { to: '/safety', label: 'Safety' },
]

/** Scroll to the top on navigation, or to an anchor once the page has rendered it. */
function useScrollTarget() {
  const { pathname, hash } = useLocation()
  useEffect(() => {
    if (!hash) { window.scrollTo(0, 0); return }
    let tries = 0
    const timer = window.setInterval(() => {
      const target = document.getElementById(decodeURIComponent(hash.slice(1)))
      if (target || ++tries > 40) {
        window.clearInterval(timer)
        target?.scrollIntoView({ block: 'start' })
      }
    }, 50)
    return () => window.clearInterval(timer)
  }, [pathname, hash])
}

function Shell({ children }: { children: React.ReactNode }) {
  useScrollTarget()
  return <div className="app">
    <a className="skip" href="#main">Skip to content</a>
    <header className="topbar">
      <div className="topbar-inner">
        <Link to="/" className="brand" aria-label="PerfPilot home"><span className="brand-mark"><Activity size={16} aria-hidden /></span>PerfPilot</Link>
        <nav className="nav" aria-label="Primary">
          {NAV.map(item => <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => isActive ? 'active' : undefined}>{item.label}</NavLink>)}
        </nav>
        <span className="mode" title="This dashboard only reads recorded evidence. It starts no model, search or Docker work.">Read-only · recorded evidence</span>
      </div>
    </header>
    <main id="main" className="content">{children}</main>
    <footer className="footer">Every number on this site is read from a hash-checked evidence bundle. Model findings are labeled; host verdicts are authoritative.</footer>
  </div>
}

export default function App() {
  return <Shell><Routes>
    <Route path="/" element={<Overview />} />
    <Route path="/investigations" element={<Investigations />} />
    <Route path="/investigations/:runId" element={<InvestigationPage />} />
    <Route path="/evaluation" element={<Evaluation />} />
    <Route path="/safety" element={<Safety />} />
    <Route path="/retrieval" element={<Navigate replace to="/evaluation#retrieval" />} />
    <Route path="/usage" element={<Navigate replace to="/safety#budget" />} />
    <Route path="*" element={<div className="state">Page not found. <Link className="text-link" to="/">Return to the overview</Link>.</div>} />
  </Routes></Shell>
}

export { status } from './format'
export { Diff, Measurement, Timeline } from './pages/Investigation'
export { Charges } from './pages/Safety'
