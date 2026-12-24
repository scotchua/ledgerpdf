export interface CertificatePickResult {
  certificateId: string
  name: string
}

export interface SignatureEntry {
  fieldName: string
  signerName?: string | null
  typedName?: string | null
  typedNameMatchesCertificate?: boolean
  reason?: string | null
  subFilter: string
  pdfSigningTime?: string
  cmsSigningTime?: string | null
  digestAlgorithm?: string
  byteRange?: [number, number, number, number]
  coveredBytes?: number
  totalBytes?: number
  coversWholeDocument?: boolean
  revisionIndex?: number | null
  docMdpP?: number | null
  integrityValid: boolean
  digestMatches?: boolean
  signatureMatches?: boolean
  trustStatus: string
  trustDisclosure?: string
  changeStatus: string
  certificate?: {
    subject: string
    commonName?: string | null
    issuer: string
    serialNumber: string
    sha256Fingerprint: string
    notBefore: string
    notAfter: string
    selfSigned: boolean
  } | null
}

export interface SignatureValidationResult {
  source_sha256: string
  signed: boolean
  signatureCount: number
  unaccountedSignatureData?: boolean
  unaccountedSignatureWarning?: string | null
  summary?: string
  revisionCount: number
  highestDocMdpP: number | null
  allIntegritiesValid: boolean
  signatures: SignatureEntry[]
  note: string
}
