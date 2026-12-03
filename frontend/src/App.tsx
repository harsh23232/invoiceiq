import { lazy, Suspense, type ReactNode } from 'react'
import { Route, Routes } from 'react-router-dom'
import { AppShell } from './components/AppShell'
import { LoadingBlock } from './components/common'

const Overview = lazy(() => import('./pages/Overview'))
const ProcessInvoice = lazy(() => import('./pages/ProcessInvoice'))
const RunDetail = lazy(() => import('./pages/RunDetail'))
const RunReport = lazy(() => import('./pages/RunReport'))
const Runs = lazy(() => import('./pages/Runs'))
const Invoices = lazy(() => import('./pages/Invoices'))
const InvoiceDetail = lazy(() => import('./pages/InvoiceDetail'))
const Reviews = lazy(() => import('./pages/Reviews'))
const ReviewDetail = lazy(() => import('./pages/ReviewDetail'))
const PurchaseOrders = lazy(() => import('./pages/PurchaseOrders'))
const PODetail = lazy(() => import('./pages/PODetail'))
const Vendors = lazy(() => import('./pages/Vendors'))
const VendorDetail = lazy(() => import('./pages/VendorDetail'))
const Policy = lazy(() => import('./pages/Policy'))
const Audit = lazy(() => import('./pages/Audit'))
const Evaluation = lazy(() => import('./pages/Evaluation'))
const SystemStatus = lazy(() => import('./pages/SystemStatus'))
const NotFound = lazy(() => import('./pages/NotFound'))
const HowItWorks = lazy(() => import('./pages/HowItWorks'))

const page = (el: ReactNode) => <Suspense fallback={<LoadingBlock rows={8} />}>{el}</Suspense>

export function App() {
  return (
    <Routes>
      <Route path="/runs/:runId/report" element={page(<RunReport />)} />
      <Route element={<AppShell />}>
        <Route index element={page(<Overview />)} />
        <Route path="process" element={page(<ProcessInvoice />)} />
        <Route path="how-it-works" element={page(<HowItWorks />)} />
        <Route path="runs" element={page(<Runs />)} />
        <Route path="runs/:runId" element={page(<RunDetail />)} />
        <Route path="invoices" element={page(<Invoices />)} />
        <Route path="invoices/:invoiceId" element={page(<InvoiceDetail />)} />
        <Route path="reviews" element={page(<Reviews />)} />
        <Route path="reviews/:reviewId" element={page(<ReviewDetail />)} />
        <Route path="purchase-orders" element={page(<PurchaseOrders />)} />
        <Route path="purchase-orders/:poId" element={page(<PODetail />)} />
        <Route path="vendors" element={page(<Vendors />)} />
        <Route path="vendors/:vendorId" element={page(<VendorDetail />)} />
        <Route path="policy" element={page(<Policy />)} />
        <Route path="audit" element={page(<Audit />)} />
        <Route path="evaluation" element={page(<Evaluation />)} />
        <Route path="system" element={page(<SystemStatus />)} />
        <Route path="*" element={page(<NotFound />)} />
      </Route>
    </Routes>
  )
}
