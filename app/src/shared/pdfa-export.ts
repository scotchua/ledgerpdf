export interface PdfAExportResult {
  profile: string
  standard: string
  source_sha256: string
  output_path: string
  output_sha256: string
  bytes: number
  structuralValidation: {
    validator: string
    profile: string
    passed: boolean
    checks: { rule: string; passed: boolean; detail: string }[]
  }
  independentValidator: {
    validator: string
    flavour: string
    status: 'RAN' | 'NOT_RUN' | 'ERROR'
    passed: boolean | null
    reason?: string
    exitCode?: number
  }
}
