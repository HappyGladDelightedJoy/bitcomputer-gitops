{{/*
이미지 문자열을 만든다. tag 가 비면 Chart.AppVersion 으로 떨어지고, latest 는
막는다.

**latest 를 막는 이유.** ArgoCD 는 매니페스트 텍스트가 안 바뀌면 "동기화됨" 이라
표시한다. latest 태그는 이미지 내용이 바뀌어도 매니페스트 텍스트는 그대로라
파드가 다른 이미지를 들고 있어도 ArgoCD 는 정상으로 읽는다 - 그 상태를 여기서
막는다.

사용: {{ include "bitcomputer.image" (dict "root" $ "image" .image) }}
  root 는 최상위 컨텍스트($), image 는 {repository, tag} 를 가진 맵이다.
*/}}
{{- define "bitcomputer.image" -}}
{{- $tag := .image.tag | default .root.Chart.AppVersion -}}
{{- if eq $tag "latest" -}}
{{- fail (printf "이미지 %s 의 태그로 latest 를 쓸 수 없다 - 태그를 명시하거나 비워서 Chart.AppVersion 을 쓴다" .image.repository) -}}
{{- end -}}
{{- printf "%s/%s:%s" .root.Values.global.registry .image.repository $tag -}}
{{- end -}}

{{/*
선택자 라벨. app.kubernetes.io/name 하나뿐이다.

**늘리면 안 된다.** 지금 poc/30-apps.yaml · poc/20-arangodb.yaml 의 Deployment
selector 가 이 라벨 하나로 되어 있다. Service·Deployment.spec.selector 는
Kubernetes 에서 불변 필드라, 여기에 라벨을 하나라도 더 붙이면 poc 매니페스트
위에 이 차트로 helm upgrade 할 때 selector 불일치로 실패하거나(Deployment) 기존
파드를 못 찾아 새로 띄우면서 다운타임이 생긴다(Service). 추가 라벨은 반드시
bitcomputer.labels 쪽에만 붙인다.

사용: {{ include "bitcomputer.selectorLabels" (dict "name" .name) }}
*/}}
{{- define "bitcomputer.selectorLabels" -}}
app.kubernetes.io/name: {{ .name }}
{{- end -}}

{{/*
자원 메타데이터 전체 라벨. selector 에는 쓰지 않는다 - 위 주석 참고.

사용: {{ include "bitcomputer.labels" (dict "name" .name "root" $) }}
*/}}
{{- define "bitcomputer.labels" -}}
{{ include "bitcomputer.selectorLabels" (dict "name" .name) }}
app.kubernetes.io/part-of: bitcomputer
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
{{- end -}}
