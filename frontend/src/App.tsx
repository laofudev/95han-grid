import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { Layout } from '@/components/Layout'
import { ResearchProvider } from '@/lib/store'
import { HomePage } from '@/pages/HomePage'
import { DetailPage } from '@/pages/DetailPage'

export default function App() {
  return (
    <ResearchProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<HomePage />} />
            <Route path="detail" element={<DetailPage />} />
            <Route path="detail/:thscode" element={<DetailPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </ResearchProvider>
  )
}
