import { Compass } from 'lucide-react'
import { Link, useLocation } from 'react-router-dom'
import { EmptyState } from '@/components/common'
import { Card } from '@/components/ui/primitives'

export default function NotFound() {
  const { pathname } = useLocation()
  return (
    <Card>
      <EmptyState icon={Compass} title="Page not found" description={<>Nothing lives at <code className="font-mono text-xs">{pathname}</code>.</>}
        action={<div className="flex gap-3 text-sm"><Link className="text-brand-600 hover:underline" to="/">Overview</Link>
          <Link className="text-brand-600 hover:underline" to="/process">Process invoice</Link><Link className="text-brand-600 hover:underline" to="/runs">Processing runs</Link></div>} />
    </Card>
  )
}
