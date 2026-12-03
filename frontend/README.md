# InvoiceIQ frontend

React 19 + TypeScript (strict) + Vite + Tailwind CSS 4. Accessible primitives from Radix (shadcn/ui style),
TanStack Query / Table, Recharts, React Hook Form + Zod, react-pdf, Lucide icons.

```powershell
npm install
npm run dev        # http://localhost:5173 - proxies /api to http://127.0.0.1:8000 (VITE_PROXY_TARGET)
npm run build      # type-check (tsc -b) + production bundle in dist/
npm run preview    # serve dist/ on :4173 with the same /api proxy
```

The backend must be running (see the root README). No API keys or secrets belong in the frontend:
the AI provider is configured only in the backend environment. All data shown comes from the API;
the UI never computes decisions.
