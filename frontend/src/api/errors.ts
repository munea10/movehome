// 오류 모델. 서버 오류 본문은 API_CONTRACT의 { code, message, retryable } 형식을 따른다.

/** 서버가 반환하는 코드(API_CONTRACT 초안) */
export type ServerErrorCode =
  | 'INVALID_INPUT'
  | 'TIMEOUT'
  | 'AI_UNAVAILABLE'
  | 'NO_EVIDENCE'
  | 'SESSION_EXPIRED'
  | 'MAP_UNAVAILABLE'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN'
  | 'CONFLICT'
  | 'CANCELLED'
  | 'NOT_IMPLEMENTED'
  // 사진 질문 거부 사유(FR-012, 팀 합의 전 확장)
  | 'PAYLOAD_TOO_LARGE'
  | 'IMAGE_REQUIRED'
  | 'IMAGE_COUNT'
  | 'IMAGE_TYPE'
  | 'IMAGE_TOO_LARGE'
  | 'IMAGE_CORRUPT'
  | 'IMAGE_DIMENSIONS'
  | 'IMAGE_ANALYSIS_UNAVAILABLE'
  // 관리자·피드백(팀 합의 전 확장)
  | 'TOO_MANY_REQUESTS'
  | 'JOB_UNAVAILABLE'
  | 'ALREADY_SUBMITTED'
  // 지도·학교·추천(feature/public-data-school-map)
  | 'DATA_UNAVAILABLE'
  | 'GEOCODER_UNAVAILABLE'

/** 프론트 전용 코드. 서버가 만들지 않으며 계약에 포함하지 않는다. */
export type ClientErrorCode = 'NETWORK_ERROR' | 'CLIENT_TIMEOUT' | 'ABORTED' | 'INVALID_RESPONSE' | 'MOCK_UNAVAILABLE' | 'UNKNOWN'

export type ApiErrorCode = ServerErrorCode | ClientErrorCode

export type ApiErrorBody = { code: string; message: string; retryable: boolean }

export class ApiError extends Error {
  /** HTTP 상태. 네트워크 실패·시간 초과처럼 응답이 없으면 0 */
  status: number
  code: ApiErrorCode
  retryable: boolean
  constructor(status: number, code: ApiErrorCode, message: string, retryable = false) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.retryable = retryable
  }
}

const SERVER_CODES: readonly ServerErrorCode[] = [
  'INVALID_INPUT', 'TIMEOUT', 'AI_UNAVAILABLE', 'NO_EVIDENCE', 'SESSION_EXPIRED', 'MAP_UNAVAILABLE',
  'UNAUTHORIZED', 'FORBIDDEN', 'CONFLICT', 'CANCELLED', 'NOT_IMPLEMENTED', 'PAYLOAD_TOO_LARGE',
  'IMAGE_REQUIRED', 'IMAGE_COUNT', 'IMAGE_TYPE', 'IMAGE_TOO_LARGE', 'IMAGE_CORRUPT', 'IMAGE_DIMENSIONS', 'IMAGE_ANALYSIS_UNAVAILABLE',
  'TOO_MANY_REQUESTS', 'JOB_UNAVAILABLE', 'ALREADY_SUBMITTED',
  'DATA_UNAVAILABLE', 'GEOCODER_UNAVAILABLE',
]

export function toApiErrorCode(code: unknown): ServerErrorCode | 'UNKNOWN' {
  return SERVER_CODES.find((serverCode) => serverCode === code) ?? 'UNKNOWN'
}

/** 화면에 보여 줄 기본 문구. 서버 message가 있으면 서버 문구를 우선한다. */
const FALLBACK_MESSAGE: Record<ApiErrorCode, string> = {
  INVALID_INPUT: '입력한 내용을 확인해 주세요.',
  TIMEOUT: '응답이 늦어지고 있어요. 잠시 후 다시 시도해 주세요.',
  CLIENT_TIMEOUT: '응답이 늦어지고 있어요. 잠시 후 다시 시도해 주세요.',
  AI_UNAVAILABLE: 'AI 답변을 지금은 만들 수 없어요(일시 장애 또는 무료 이용 한도). 잠시 후 다시 시도해 주세요. 다른 기능은 계속 이용할 수 있어요.',
  NO_EVIDENCE: '관련 근거를 찾지 못해 답변을 드리기 어려워요.',
  SESSION_EXPIRED: '세션이 종료되었거나 만료되었습니다. 다시 이용해 주세요.',
  MAP_UNAVAILABLE: '지도를 불러오지 못했어요. 목록은 그대로 볼 수 있어요.',
  UNAUTHORIZED: '인증이 필요해요. 다시 로그인해 주세요.',
  FORBIDDEN: '이 작업을 할 수 있는 권한이 없어요.',
  CONFLICT: '이미 진행 중인 작업이 있어요. 끝난 뒤 다시 시도해 주세요.',
  CANCELLED: '대화나 생활 조건이 바뀌어 이전 요청을 취소했어요. 다시 질문해 주세요.',
  NOT_IMPLEMENTED: '아직 실제 서버에 연결되지 않은 기능이에요.',
  PAYLOAD_TOO_LARGE: '요청 크기가 너무 커요.',
  IMAGE_REQUIRED: '사진 1장을 함께 올려 주세요.',
  IMAGE_COUNT: '사진은 한 번에 1장만 올릴 수 있어요.',
  IMAGE_TYPE: 'JPG 또는 PNG 사진만 올릴 수 있어요.',
  IMAGE_TOO_LARGE: '사진은 10MB 이하만 올릴 수 있어요.',
  IMAGE_CORRUPT: '사진을 열 수 없어요. 다른 사진을 올려 주세요.',
  IMAGE_DIMENSIONS: '사진 해상도가 너무 커요. 크기를 줄여 다시 올려 주세요.',
  IMAGE_ANALYSIS_UNAVAILABLE: '개인정보 보호 조건이 확인되지 않아 지금은 사진 분석을 사용할 수 없어요.',
  TOO_MANY_REQUESTS: '요청이 너무 많아요. 잠시 후 다시 시도해 주세요.',
  JOB_UNAVAILABLE: '이 데이터는 지금 서버에서 갱신할 수 없어요. 데이터 상태의 사유를 확인해 주세요.',
  ALREADY_SUBMITTED: '이 답변에 대한 의견은 이미 받았어요.',
  DATA_UNAVAILABLE: '이 기능에 필요한 자료가 아직 준비되지 않았어요. 자료가 준비되면 이용할 수 있어요.',
  GEOCODER_UNAVAILABLE: '지금은 주소를 위치로 바꿀 수 없어요. 도시철도역 이름이나 학교 이름으로 찾아 주세요.',
  NETWORK_ERROR: '네트워크 연결을 확인해 주세요.',
  ABORTED: '요청이 취소됐어요.',
  INVALID_RESPONSE: '응답 형식을 확인할 수 없어요. 잠시 후 다시 시도해 주세요.',
  MOCK_UNAVAILABLE: '개발용 예시 API를 시작하지 못했어요. 페이지를 새로고침해 주세요.',
  UNKNOWN: '정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.',
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message || FALLBACK_MESSAGE[error.code]
  return FALLBACK_MESSAGE.UNKNOWN
}

export function fallbackMessage(code: ApiErrorCode): string {
  return FALLBACK_MESSAGE[code]
}
