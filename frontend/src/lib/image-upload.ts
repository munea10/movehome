// 안내문 사진 업로드 검사(FR-012): JPG·PNG, 10MB 이하, 1장. 명세서에 없는 제한(해상도 등)은 두지 않는다.
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
export const IMAGE_TYPES = ['image/jpeg', 'image/png']
export const IMAGE_ACCEPT = IMAGE_TYPES.join(',')

export type ImageProblem = 'type' | 'size' | 'empty' | 'corrupt'
export const IMAGE_ERROR_TEXT: Record<ImageProblem, string> = {
  type: 'JPG 또는 PNG 사진만 올릴 수 있어요.',
  size: '사진은 10MB 이하만 올릴 수 있어요.',
  empty: '비어 있는 파일이에요. 다른 사진을 선택해 주세요.',
  corrupt: '사진을 열 수 없어요. 파일이 손상됐을 수 있으니 다른 사진을 선택해 주세요.',
}

const startsWith = (bytes: Uint8Array, signature: number[]) => signature.every((value, i) => bytes[i] === value)

/** 확장자·MIME만 바꾼 파일과 손상된 파일을 걸러 낸다. 사진 내용은 읽거나 분석하지 않는다. */
export async function checkImageFile(file: File): Promise<ImageProblem | null> {
  if (!IMAGE_TYPES.includes(file.type)) return 'type'
  if (file.size === 0) return 'empty'
  if (file.size > MAX_IMAGE_BYTES) return 'size'
  try {
    const head = new Uint8Array(await file.slice(0, 8).arrayBuffer())
    const isJpeg = startsWith(head, [0xff, 0xd8, 0xff])
    const isPng = startsWith(head, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
    if (!(file.type === 'image/jpeg' ? isJpeg : isPng)) return isJpeg || isPng ? 'type' : 'corrupt'
    // 브라우저가 실제로 그릴 수 있는 이미지인지 확인한다(미지원 환경에서는 건너뜀).
    if (typeof createImageBitmap === 'function') (await createImageBitmap(file)).close()
  } catch {
    return 'corrupt'
  }
  return null
}

export function formatFileSize(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)}MB` : `${Math.max(1, Math.round(bytes / 1024))}KB`
}
