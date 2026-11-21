/** 주소창의 ?mock=... 값(개발 전용). Mock 응답이 화면 확인용 시나리오를 따르게 한다. */
export const scenario = () => new URLSearchParams(window.location.search).get('mock')
