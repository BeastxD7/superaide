import type { Metadata } from 'next'
import { FactoryProjectPage } from '@/app/(site)/dashboard/pages'

export const metadata: Metadata = { title: 'Factory project' }

export default function Page() {
  return <FactoryProjectPage />
}
