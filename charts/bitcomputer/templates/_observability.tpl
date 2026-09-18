{{/*
앱 컨테이너 하나의 env 목록(YAML 문자열)을 만든다. 비면 빈 문자열이다.

사용: {{ include "bitcomputer.appEnv" (dict "name" $name "app" $app "root" $root) }}
  name  .Values.apps 의 키. OTEL_SERVICE_NAME 기본값이 된다
  app   그 키의 값
  root  최상위 컨텍스트($)

**observability.enabled(전역)와 apps.<name>.observability.enabled 가 둘 다 true
일 때만 OTel 변수를 넣는다.** 별도 observability.rum.enabled 는 frontend 의
브라우저 설정만 넣는다. 둘 다 꺼져 있으면 apps.<name>.env 를 그대로 돌려준다.

**HOST_IP 가 맨 앞이어야 한다.** 쿠버네티스는 $(VAR) 를 목록에서 앞에 정의된
변수로만 펼친다. 뒤에 두면 엔드포인트가 "http://$(HOST_IP):4317" 글자 그대로
남고, SDK 는 그 주소를 못 풀어 조용히 내보내기를 포기한다.

**POD_IP 도 OTEL_RESOURCE_ATTRIBUTES 보다 앞에 있어야 한다.** 거기 넣는
k8s.pod.ip 는 노드 Collector k8s_attributes 의 1순위 연결 키다. hostPort 를 거친
연결의 원본 IP 가 파드 IP 라는 보장이 없어, 앱이 자기 IP 를 직접 싣는다.

**OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE 는 delta 로 고정한다.** 게이트웨이
Collector(envs/prod/observability/gateway-values.yaml)는 replicaCount: 2 로 떠 있고
gRPC max_connection_age 로 커넥션을 주기적으로 다른 레플리카로 옮긴다. Datadog
exporter 의 cumulative→delta 변환 상태는 인스턴스별로 따로 쌓이므로, 에이전트가
기본값인 cumulative 로 내보내면 같은 시리즈의 포인트가 두 레플리카를 오가며 최대
2배까지 이중 집계된다. 에이전트가 애초에 delta 로 내보내면 게이트웨이 쪽에
누적 상태가 필요 없어 어느 레플리카로 가든 문제가 없다 - Datadog 도 OTel 계측에는
delta 를 권장한다. python 앱은 아직 OTel 메트릭을 내지 않아 효과가 없지만, 값을
넣어도 해가 없고 공용 OTel 묶음이라 java/python 분기 전에 넣는 편이 더 간단하다.

**JAVA_TOOL_OPTIONS 는 합친다.** env 는 envFrom(ConfigMap)보다 우선이라 그냥
넣으면 기존 옵션이 사라진다. 어느 값을 고르는지는 평소와 같고(apps.<name>.env
값, 없으면 config.JAVA_TOOL_OPTIONS), 목록 안 위치와 $(VAR) 해석도 켜기 전과
같게 둔다. python 앱에는 넣지 않는다.
  - apps.<name>.env 에 있으면 그 자리에서 value 만 "-javaagent:<경로> <기존 값>"
    으로 바꾼다. 앞으로 끌어올리면 그 값이 참조하던 앞쪽 env 의 $(VAR) 가 안 펼쳐진다.
  - 없으면 config 값을 붙여 아래 OTel 묶음에 넣는다. ConfigMap(envFrom) 값은
    kubelet 이 펼치지 않으므로 "$" 를 "$$" 로 바꿔 글자 그대로 남긴다.
  - valueFrom 으로 준 것은 합칠 수 없어 렌더를 실패시킨다.

java runtime 은 spring-boot(apps/api) 하나다. 스위치를 켜면 JSON 로그도 켜진다는
뜻을 python 과 맞추려고 Spring Boot 구조화 로그(logstash)를 켜고, 여러 줄로
찍혀 JSON 줄을 깨는 show-sql 을 끈다.

차트가 넣는 이름을 apps.<name>.env 에 또 적으면 렌더를 실패시킨다 - 같은 이름이
둘이면 어느 값이 이길지 적용 도구마다 다르다.
*/}}
{{- define "bitcomputer.appEnv" -}}
{{- $name := .name -}}
{{- $app := .app -}}
{{- $root := .root -}}
{{- $global := $root.Values.observability | default (dict) -}}
{{- $otel := $app.observability | default (dict) -}}
{{- $env := $app.env | default (list) -}}
{{- if and $global.enabled $otel.enabled -}}
{{- $runtime := $otel.runtime | default "" -}}
{{- if not (has $runtime (list "java" "python")) -}}
{{- fail (printf "apps.%s.observability.runtime 은 java 또는 python 이어야 한다(지금: %q)" $name $runtime) -}}
{{- end -}}
{{- $environment := required "observability.environment 가 비었다" $global.environment -}}
{{- $reserved := list "HOST_IP" "POD_IP" "OTEL_SERVICE_NAME" "OTEL_EXPORTER_OTLP_ENDPOINT" "OTEL_EXPORTER_OTLP_PROTOCOL" "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE" "OTEL_RESOURCE_ATTRIBUTES" "OTEL_LOGS_EXPORTER" "OTEL_PYTHON_LOG_CORRELATION" "LOGGING_STRUCTURED_FORMAT_CONSOLE" "SPRING_JPA_SHOW_SQL" -}}
{{- $agent := printf "-javaagent:%s" $global.javaAgentPath -}}
{{- $appJavaOpts := false -}}
{{- $rest := list -}}
{{- range $env -}}
{{- if has .name $reserved -}}
{{- fail (printf "apps.%s.env 의 %s 는 observability 가 켜지면 차트가 넣는다 - env 에서 뺀다" $name .name) -}}
{{- else if and (eq $runtime "java") (eq .name "JAVA_TOOL_OPTIONS") -}}
{{- if .valueFrom -}}
{{- fail (printf "apps.%s.env 의 JAVA_TOOL_OPTIONS 는 value 로만 줄 수 있다 - valueFrom 은 -javaagent 와 합칠 수 없다" $name) -}}
{{- end -}}
{{- /* 원래 자리에서 값만 바꾼다. 앞쪽 env 를 참조하는 $(VAR) 가 그대로 펼쳐진다. */ -}}
{{- $rest = append $rest (dict "name" .name "value" (printf "%s %s" $agent (.value | default "" | toString) | trim)) -}}
{{- $appJavaOpts = true -}}
{{- else -}}
{{- $rest = append $rest . -}}
{{- end -}}
{{- end -}}
{{- $tag := $app.image.tag | default $root.Chart.AppVersion -}}
{{- $out := list (dict "name" "HOST_IP" "valueFrom" (dict "fieldRef" (dict "apiVersion" "v1" "fieldPath" "status.hostIP"))) -}}
{{- $out = append $out (dict "name" "POD_IP" "valueFrom" (dict "fieldRef" (dict "apiVersion" "v1" "fieldPath" "status.podIP"))) -}}
{{- $out = append $out (dict "name" "OTEL_SERVICE_NAME" "value" ($otel.serviceName | default $name)) -}}
{{- $out = append $out (dict "name" "OTEL_EXPORTER_OTLP_ENDPOINT" "value" (printf "http://$(HOST_IP):%d" ($global.otlpPort | int))) -}}
{{- $out = append $out (dict "name" "OTEL_EXPORTER_OTLP_PROTOCOL" "value" "grpc") -}}
{{- /* 게이트웨이 2대 + 커넥션 로테이션 조합에서 cumulative→delta 상태가 인스턴스별로
     갈라져 이중 집계되는 것을 막는다. 위 doc 주석 참고. */ -}}
{{- $out = append $out (dict "name" "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE" "value" "delta") -}}
{{- $out = append $out (dict "name" "OTEL_RESOURCE_ATTRIBUTES" "value" (printf "deployment.environment=%s,service.version=%s,k8s.pod.ip=$(POD_IP)" $environment $tag)) -}}
{{- $out = append $out (dict "name" "OTEL_LOGS_EXPORTER" "value" "none") -}}
{{- if eq $runtime "java" -}}
{{- if not $appJavaOpts -}}
{{- $configJavaOpts := "" -}}
{{- if hasKey ($root.Values.config | default (dict)) "JAVA_TOOL_OPTIONS" -}}
{{- /* envFrom 값은 kubelet 이 펼치지 않는다. env value 로 옮기면 펼쳐지므로 $ 를 이스케이프한다. */ -}}
{{- $configJavaOpts = index $root.Values.config "JAVA_TOOL_OPTIONS" | toString | replace "$" "$$" -}}
{{- end -}}
{{- $out = append $out (dict "name" "JAVA_TOOL_OPTIONS" "value" (printf "%s %s" $agent $configJavaOpts | trim)) -}}
{{- end -}}
{{- $out = append $out (dict "name" "LOGGING_STRUCTURED_FORMAT_CONSOLE" "value" "logstash") -}}
{{- $out = append $out (dict "name" "SPRING_JPA_SHOW_SQL" "value" "false") -}}
{{- else -}}
{{- $out = append $out (dict "name" "OTEL_PYTHON_LOG_CORRELATION" "value" "true") -}}
{{- end -}}
{{- $env = concat $out $rest -}}
{{- end -}}
{{- /* RUM 설정은 frontend 의 런타임 env 에만 넣는다. 서버 OTel 스위치와 독립적이다. */ -}}
{{- $rum := $global.rum | default (dict) -}}
{{- if and (eq $name "frontend") $rum.enabled -}}
{{- $applicationId := required "observability.rum.applicationId 가 비었다" $rum.applicationId -}}
{{- $clientToken := required "observability.rum.clientToken 은 공개 browser client token 이어야 한다" $rum.clientToken -}}
{{- if or (not (regexMatch "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" $applicationId)) (eq $applicationId "00000000-0000-0000-0000-000000000000") -}}
{{- fail "observability.rum.applicationId 는 Datadog RUM application UUID 여야 한다" -}}
{{- end -}}
{{- if not (regexMatch "^pub[a-zA-Z0-9]{16,128}$" $clientToken) -}}
{{- fail "observability.rum.clientToken 은 pub 로 시작하는 공개 browser client token 이어야 한다(API/application key 금지)" -}}
{{- end -}}
{{- if ne $rum.site "ap1.datadoghq.com" -}}
{{- fail "현재 frontend RUM 이 지원하는 site 는 ap1.datadoghq.com 이다" -}}
{{- end -}}
{{- $rumNames := list "RUM_ENABLED" "RUM_APPLICATION_ID" "RUM_CLIENT_TOKEN" "RUM_SITE" -}}
{{- range $env -}}
{{- if has .name $rumNames -}}
{{- fail (printf "apps.frontend.env 의 %s 는 observability.rum 이 켜지면 차트가 넣는다 - env 에서 뺀다" .name) -}}
{{- end -}}
{{- end -}}
{{- $env = append $env (dict "name" "RUM_ENABLED" "value" "true") -}}
{{- $env = append $env (dict "name" "RUM_APPLICATION_ID" "value" $applicationId) -}}
{{- $env = append $env (dict "name" "RUM_CLIENT_TOKEN" "value" $clientToken) -}}
{{- $env = append $env (dict "name" "RUM_SITE" "value" $rum.site) -}}
{{- end -}}
{{- if $env -}}
{{- toYaml $env -}}
{{- end -}}
{{- end -}}
