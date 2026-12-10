import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { DEFAULT_WINDOW, detailHref, homeHref, parseMode, parseWindow } from '@/lib/modeUrl'

export function Layout() {
  const loc = useLocation()
  const onDetail = loc.pathname.startsWith('/detail')
  const sp = new URLSearchParams(loc.search)
  const mode = parseMode(sp.get('mode'))
  const intraday = mode === 'intraday'
  const w = parseWindow(sp.get('w'), mode)

  // 详情页：顶部「日线/分时」切换当前这只 ETF 的模式（保留标的），不跳回首页
  const detailCode = onDetail ? decodeURIComponent(loc.pathname.replace(/^\/detail\/?/, '')) : ''
  const pillHref = (m: 'daily' | 'intraday') => {
    const mw = m === mode ? w : DEFAULT_WINDOW[m]
    if (onDetail && detailCode) return detailHref(detailCode, m, mw)
    return homeHref(m, mw)
  }
  // 「超额收益榜」：回到榜单并保留当前 mode / w
  const boardHref = homeHref(mode, w)
  const boardActive = loc.pathname === '/'

  return (
    <div className="min-h-full flex flex-col xh-shell">
      <header className="xh-header sticky top-0 z-30">
        <div className="xh-wrap px-4 pt-3 pb-2 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="xh-logo" aria-hidden>
              罗
            </div>
            <div className="min-w-0">
              <div className="text-[17px] font-bold tracking-wide text-white truncate">ETF网格罗盘</div>
              <div className="text-[11px] text-orange-100/85 truncate">
                {intraday ? '分时高频版 · 新浪分钟线回测' : '日线稳健版 · 抄作业到券商条件单'}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <NavLink to={pillHref('daily')} className={`xh-pill ${!intraday ? '' : 'xh-pill-muted'}`}>日线</NavLink>
            <NavLink to={pillHref('intraday')} className={`xh-pill ${intraday ? '' : 'xh-pill-muted'}`}>分时</NavLink>
          </div>
        </div>
        <nav className="xh-wrap px-4 pb-2.5 flex gap-1.5 overflow-x-auto">
          <NavLink to={boardHref} end className={() => `xh-tab ${boardActive ? 'xh-tab-on' : ''}`}>
            超额收益榜
          </NavLink>
          <NavLink to={onDetail ? loc.pathname + loc.search : detailHref('159915.SZ', mode, w)} className={({ isActive }) => `xh-tab ${isActive || onDetail ? 'xh-tab-on' : ''}`}>
            标的详情
          </NavLink>
        </nav>
      </header>

      <main className="flex-1 xh-wrap w-full px-3 sm:px-4 py-4">
        <Outlet />
      </main>

      <footer className="xh-footer">
        <div className="xh-wrap px-4 py-3 text-center text-[11px] text-stone-500 leading-relaxed">
          历史回测不代表未来表现 · 参数按窗口内超额 Alpha 选取 · 请到券商 APP 自行下单
          <div className="mt-1 text-stone-400">© 2026 公众号「95后小韩」</div>
        </div>
      </footer>
    </div>
  )
}
