import type { ReactNode } from 'react';

// Examples belong to the presentation only. API records, exports and reports keep their original values.
export function ExampleReading({ value, example }: { value?: ReactNode; example: ReactNode }) {
  if (value != null && value !== 'Нет данных') return <>{value}</>;
  return <>{example} <small className="example-source">Демо</small></>;
}
