import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { z } from 'zod'
import { api, ApiError, newIdempotencyKey } from '@/lib/api'
import type { ReviewDetail } from '@/lib/types'
import { Callout } from '../common'
import { Button, Input, Label, Select, Textarea } from '../ui/primitives'
import { Dialog, DialogContent } from '../ui/overlay'

export type ReviewAction = 'NOTE' | 'REQUEST_CORRECTION' | 'EXTERNAL_VERIFICATION' | 'CONFIRM_PO' | 'REVALIDATE' | 'REJECT' | 'CORRECTED_INVOICE'

const TITLES: Record<ReviewAction, { title: string; description: string; confirm: string; danger?: boolean }> = {
  NOTE: { title: 'Add a review note', description: 'Notes are appended to the review history and the audit trail.', confirm: 'Add note' },
  REQUEST_CORRECTION: { title: 'Request a corrected invoice', description: 'Marks the review as awaiting a corrected invoice. InvoiceIQ has no e-mail integration: nothing is sent to the vendor.', confirm: 'Record request' },
  EXTERNAL_VERIFICATION: { title: 'Record external verification', description: 'Record the outcome of the call-back the policy requires for changed bank details. It is stored as you report it; it does not clear the hold and never changes vendor bank records.', confirm: 'Record verification' },
  CONFIRM_PO: { title: 'Confirm the purchase order', description: 'Starts a new run that re-checks ownership, status, lines, tolerances and remaining balance against the PO you confirm. Confirming a wrong PO simply holds the invoice again.', confirm: 'Confirm PO and revalidate' },
  REVALIDATE: { title: 'Revalidate', description: 'Re-runs the complete pipeline on the same document against the current ledger and policy.', confirm: 'Start revalidation' },
  REJECT: { title: 'Reject invoice', description: 'Closes the review and marks the ledger record REJECTED. It never consumed PO authorisation and still does not. A documented reason is mandatory.', confirm: 'Reject invoice', danger: true },
  CORRECTED_INVOICE: { title: 'Upload corrected invoice', description: 'The corrected PDF is processed as a new run linked to this review. A HOLD/REJECTED number is eligible for resubmission; every check runs again.', confirm: 'Upload and process' },
}

const schema = z.object({
  notes: z.string().max(4000).optional(),
  reason: z.string().max(4000).optional(),
  po_id: z.string().max(16).optional(),
  method: z.enum(['PHONE_CALLBACK', 'VIDEO_CALL', 'IN_PERSON', 'OTHER']).optional(),
  outcome: z.enum(['CONFIRMED_MASTER_DETAILS', 'CONFIRMED_NEW_DETAILS', 'UNABLE_TO_VERIFY']).optional(),
  reference: z.string().max(200).optional(),
})
type Form = z.infer<typeof schema>

function draftMessage(r: ReviewDetail): string {
  const issues = r.decision?.validation_results.filter((x) => x.status === 'FAIL').map((x) => `- ${x.message}`) ?? []
  return `Subject: Corrected invoice required - ${r.invoice_number ?? 'invoice without number'}\n\nDear ${r.vendor_name ?? 'supplier'},\n\n` +
    `We cannot process invoice ${r.invoice_number ?? '(no invoice number)'} in its current form:\n${issues.join('\n') || '- see attached notes'}\n\n` +
    'Please send a corrected invoice.\n\nAccounts Payable'
}

export function ReviewActionDialog({ action, review, open, onOpenChange }: {
  action: ReviewAction; review: ReviewDetail; open: boolean; onOpenChange: (v: boolean) => void
}) {
  const t = TITLES[action]
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [file, setFile] = useState<File | null>(null)
  const [fileKey] = useState(newIdempotencyKey)
  const { register, handleSubmit, setError, formState: { errors } } = useForm<Form>({
    resolver: zodResolver(schema),
    defaultValues: { po_id: review.suggested_po_id ?? review.candidate_po_ids[0] ?? '', method: 'PHONE_CALLBACK', outcome: 'CONFIRMED_MASTER_DETAILS' },
  })
  const mutation = useMutation({
    mutationFn: async (f: Form) => {
      const id = review.review_id
      switch (action) {
        case 'NOTE': return api.resolveReview(id, { action, notes: f.notes })
        case 'REQUEST_CORRECTION': return api.resolveReview(id, { action, notes: f.notes })
        case 'EXTERNAL_VERIFICATION': return api.resolveReview(id, { action, notes: f.notes, verification: { method: f.method, outcome: f.outcome, reference: f.reference || null } })
        case 'CONFIRM_PO': return api.resolveReview(id, { action, po_id: f.po_id?.trim(), notes: f.notes })
        case 'REVALIDATE': return api.revalidateReview(id, { notes: f.notes || null })
        case 'REJECT': return api.resolveReview(id, { action, reason: f.reason })
        case 'CORRECTED_INVOICE': {
          if (!file) throw new ApiError(422, 'VALIDATION_ERROR', 'Choose the corrected PDF first.')
          const res = await api.processUpload(file, fileKey, id)
          return { review, run_id: res.run_id, message: 'Corrected invoice queued' }
        }
      }
    },
    onSuccess: (res) => {
      toast.success(res.message)
      for (const k of [['review', review.review_id], ['reviews'], ['invoice'], ['invoices'], ['audit'], ['dashboard']]) void qc.invalidateQueries({ queryKey: k })
      onOpenChange(false)
      if (res.run_id) navigate(`/runs/${res.run_id}`)
    },
  })
  const submit = handleSubmit((f) => {
    if ((action === 'NOTE' || action === 'REQUEST_CORRECTION' || action === 'EXTERNAL_VERIFICATION' || action === 'CONFIRM_PO') && (!f.notes || f.notes.trim().length < 3))
      return setError('notes', { message: 'A short note explaining the action is required.' })
    if (action === 'REJECT' && (!f.reason || f.reason.trim().length < 10))
      return setError('reason', { message: 'Document the reason for rejection (at least 10 characters).' })
    if (action === 'CONFIRM_PO' && !f.po_id?.trim()) return setError('po_id', { message: 'Choose or enter the PO number.' })
    mutation.mutate(f)
  })
  const err = mutation.error instanceof Error ? mutation.error.message : null
  const poOptions = Array.from(new Set([review.suggested_po_id, ...review.candidate_po_ids].filter(Boolean))) as string[]

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title={t.title} description={t.description}>
        <form onSubmit={submit} className="space-y-3" noValidate>
          {action === 'CONFIRM_PO' && (
            <div>
              <Label htmlFor="po_id" hint={poOptions.length ? `suggested: ${poOptions.join(', ')}` : undefined}>PO number</Label>
              <Input id="po_id" list="po-options" placeholder="PO-1006" {...register('po_id')} aria-invalid={Boolean(errors.po_id)} />
              <datalist id="po-options">{poOptions.map((p) => <option key={p} value={p} />)}</datalist>
              {errors.po_id && <p className="mt-1 text-xs text-reject">{errors.po_id.message}</p>}
            </div>
          )}
          {action === 'EXTERNAL_VERIFICATION' && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div><Label htmlFor="method">Method</Label>
                <Select id="method" {...register('method')}><option value="PHONE_CALLBACK">Phone call-back (number on file)</option><option value="VIDEO_CALL">Video call</option><option value="IN_PERSON">In person</option><option value="OTHER">Other</option></Select></div>
              <div><Label htmlFor="outcome">Outcome reported</Label>
                <Select id="outcome" {...register('outcome')}><option value="CONFIRMED_MASTER_DETAILS">Vendor confirmed the master details</option><option value="CONFIRMED_NEW_DETAILS">Vendor confirmed the new details</option><option value="UNABLE_TO_VERIFY">Unable to verify</option></Select></div>
              <div className="sm:col-span-2"><Label htmlFor="reference" hint="optional">Reference</Label><Input id="reference" placeholder="Call reference or contact used" {...register('reference')} /></div>
            </div>
          )}
          {action === 'CORRECTED_INVOICE' && (
            <div>
              <Label htmlFor="corrected">Corrected invoice (PDF)</Label>
              <input id="corrected" type="file" accept="application/pdf,.pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                className="block w-full text-sm file:mr-3 file:rounded-md file:border file:border-line-strong file:bg-white file:px-3 file:py-1.5 file:text-sm" />
            </div>
          )}
          {action === 'REQUEST_CORRECTION' && (
            <div>
              <Label>Draft message to the vendor <span className="font-normal text-hold">(draft only - not sent)</span></Label>
              <Textarea readOnly value={draftMessage(review)} className="min-h-[150px] font-mono text-xs" aria-label="Draft correction request" />
              <Button type="button" size="sm" variant="link" onClick={() => { void navigator.clipboard?.writeText(draftMessage(review)); toast.info('Draft copied') }}>Copy draft</Button>
            </div>
          )}
          {action === 'REJECT' ? (
            <div><Label htmlFor="reason">Reason for rejection</Label>
              <Textarea id="reason" placeholder="Why this invoice must not be paid" {...register('reason')} aria-invalid={Boolean(errors.reason)} />
              {errors.reason && <p className="mt-1 text-xs text-reject">{errors.reason.message}</p>}</div>
          ) : action !== 'CORRECTED_INVOICE' && (
            <div><Label htmlFor="notes" hint={action === 'REVALIDATE' ? 'optional' : undefined}>Notes</Label>
              <Textarea id="notes" placeholder="What you checked and why" {...register('notes')} aria-invalid={Boolean(errors.notes)} />
              {errors.notes && <p className="mt-1 text-xs text-reject">{errors.notes.message}</p>}</div>
          )}
          {err && <Callout tone="reject" title="The action was not recorded">{err}</Callout>}
          <div className="flex justify-end gap-2 border-t border-line pt-3">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" variant={t.danger ? 'danger' : 'primary'} loading={mutation.isPending}>{t.confirm}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
