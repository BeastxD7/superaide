import type { Metadata } from 'next'
import { FactoryPage } from '@/app/(site)/dashboard/pages'

export const metadata: Metadata = { title: 'Software factory' }

export default function Page() {
  return <FactoryPage />
}
