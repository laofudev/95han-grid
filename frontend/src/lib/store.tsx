import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { ResearchRequest, ResearchResult } from './api'
import { fetchSettingsDefaults, runResearch, type SettingsDefaults } from './api'

const defaultForm: ResearchRequest = {
  thscode: '510300.SH',
  start: '2022-01-04',
  end: '2026-12-10',
  // 服务端告知已配置扶摇 Key 时保持不勾选（用真实数据）；未配置时改为勾选
  use_synthetic: false,
  budget: 100000,
  reserve_cash: 10000,
  fee_buffer: 500,
  commission_rate: 0.00025,
  min_commission: 5,
  stress_ratio: 0.2,
  max_stress_loss_rate: 0.2,
  settlement: 'T+1',
  net_margin_lambda: 0,
  demo_example_46: false,
}

type Store = {
  form: ResearchRequest
  setForm: (f: ResearchRequest) => void
  result: ResearchResult | null
  loading: boolean
  error: string | null
  run: (override?: Partial<ResearchRequest>) => Promise<void>
  defaults: SettingsDefaults | null
}

const Ctx = createContext<Store | null>(null)

export function ResearchProvider({ children }: { children: ReactNode }) {
  const [form, setForm] = useState(defaultForm)
  const [result, setResult] = useState<ResearchResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [defaults, setDefaults] = useState<SettingsDefaults | null>(null)
  const touched = useRef(false)

  useEffect(() => {
    fetchSettingsDefaults()
      .then((d) => {
        setDefaults(d)
        if (touched.current) return
        setForm((f) => ({
          ...f,
          start: d.default_start || f.start,
          end: d.default_end || f.end,
          use_synthetic: d.fuyao_key_configured ? false : true,
        }))
      })
      .catch(() => undefined)
  }, [])

  const value = useMemo<Store>(
    () => ({
      form,
      setForm: (f) => {
        touched.current = true
        setForm(f)
      },
      result,
      loading,
      error,
      defaults,
      run: async (override) => {
        setLoading(true)
        setError(null)
        try {
          const body = { ...form, ...override }
          touched.current = true
          if (override) setForm(body)
          const r = await runResearch(body)
          setResult(r)
        } catch (e) {
          setError(e instanceof Error ? e.message : String(e))
        } finally {
          setLoading(false)
        }
      },
    }),
    [form, result, loading, error, defaults],
  )

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useResearch() {
  const v = useContext(Ctx)
  if (!v) throw new Error('ResearchProvider missing')
  return v
}
