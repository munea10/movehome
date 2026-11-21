import type { BenefitDetailResponse } from '@/api/types'
import { benefitPreview } from '@/components/home/preview-data'

// ⚠️ 개발용 예시 상세. 실제 정책 내용·금액·기한·연락처·공식 출처가 아니다.
// 확인되지 않은 항목(문의처, 신청 기간, 기준일, 원문 링크)은 임의로 만들지 않고 null로 둔다.
export const benefitDetails: Record<string, BenefitDetailResponse> = Object.fromEntries(
  benefitPreview.items.map((item) => [
    item.id,
    {
      ...item,
      isMock: true,
      content: `${item.summary}\n\n이 항목은 화면 확인용 예시예요. 실제 지원 내용은 공공서비스 정보가 연동되면 표시돼요.`,
      contact: null,
      applyPeriod: null,
      notice: '지원 대상 및 신청 가능 여부는 해당 기관에서 최종 확인해 주세요.',
    },
  ]),
)
