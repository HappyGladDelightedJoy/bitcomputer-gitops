{{/*
앱 하나(Service + Deployment + 조건부 HPA)를 렌더한다.

사용: {{ include "bitcomputer.app" (dict "name" $name "app" $app "root" $) }}
  name  .Values.apps 의 키(=Deployment/Service 이름, app.kubernetes.io/name 값)
  app   그 키의 값(image·port·probes·... 를 담은 맵)
  root  최상위 컨텍스트($) - Values·Chart·Release 를 읽는 데 쓴다

HPA 는 autoscaling.max > 1 일 때만 만든다. 그때는 replicas 를 아예 적지 않는다 -
HPA 가 관리하는 필드에 고정값을 같이 두면 배포할 때마다 replicas 가 min 으로
되돌아가려는 힘과 HPA 가 정한 값 사이에서 흔들릴 수 있다.
*/}}
{{- define "bitcomputer.app" -}}
{{- $name := .name -}}
{{- $app := .app -}}
{{- $root := .root -}}
{{- $ns := $root.Release.Namespace -}}
{{- $labels := include "bitcomputer.labels" (dict "name" $name "root" $root) -}}
{{- $selector := include "bitcomputer.selectorLabels" (dict "name" $name) -}}
{{- $image := include "bitcomputer.image" (dict "root" $root "image" $app.image) -}}
{{- $pullPolicy := $app.imagePullPolicy | default $root.Values.global.imagePullPolicy -}}
{{- $nodeGroup := $app.nodeGroup | default "general" -}}
{{- $hpaEnabled := and $app.autoscaling (gt ($app.autoscaling.max | int) 1) -}}
{{- $certificateStorage := and (eq $name "spring-boot") (ne ($root.Values.storage.efs.accessPoints.certificates | default "") "") -}}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $name }}
  namespace: {{ $ns }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  selector:
    {{- $selector | nindent 4 }}
  ports:
    - name: http
      port: {{ $app.port }}
      targetPort: {{ $app.port }}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $name }}
  namespace: {{ $ns }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  {{- if not $hpaEnabled }}
  replicas: {{ ($app.autoscaling.min | default 1) }}
  {{- end }}
  {{- if $app.strategy }}
  strategy:
    {{- toYaml $app.strategy | nindent 4 }}
  {{- end }}
  selector:
    matchLabels:
      {{- $selector | nindent 6 }}
  template:
    metadata:
      annotations:
        # ConfigMap 은 envFrom 으로 주입된다 - 값이 바뀌어도 파드 환경변수는 기동
        # 시점에 고정이라 재기동 없이는 반영되지 않는다. 렌더된 ConfigMap 의 해시를
        # 파드 템플릿에 넣어 값이 바뀌면 Argo CD 가 롤링 업데이트를 하게 만든다.
        # 시크릿은 ESO 가 클러스터에서 만들므로 여기서 해시를 낼 수 없다(회전 시
        # 수동 재기동이 필요하다).
        checksum/config: {{ include (print $root.Template.BasePath "/configmap.yaml") $root | sha256sum }}
      labels:
        {{- $selector | nindent 8 }}
    spec:
      {{- if $app.serviceAccountName }}
      serviceAccountName: {{ $app.serviceAccountName }}
      {{- end }}
      nodeSelector:
        workload: {{ $nodeGroup }}
      {{- if eq $nodeGroup "ai" }}
      # Karpenter 의 ai NodePool 이 이 노드에 같은 taint 를 준다(설계 문서 1.8).
      tolerations:
        - key: workload
          operator: Equal
          value: ai
          effect: NoSchedule
      {{- end }}
      {{- if $app.initContainers }}
      # tpl 로 한 번 더 돌린다 - initContainers 값 안에서 다른 app 의 이미지를
      # bitcomputer.image 헬퍼로 계산해 쓰는 경우(xraygraph 의 squid-loader)가
      # 있어서다. 그런 참조가 없는 값은 toYaml 과 동일하게 그대로 나온다.
      initContainers:
        {{- tpl (toYaml $app.initContainers) $root | nindent 8 }}
      {{- end }}
      containers:
        - name: {{ $name }}
          image: {{ $image }}
          imagePullPolicy: {{ $pullPolicy }}
          {{- if $app.command }}
          command:
            {{- toYaml $app.command | nindent 12 }}
          {{- end }}
          ports:
            - name: http
              containerPort: {{ $app.port }}
          envFrom:
            - configMapRef:
                name: bitcomputer-config
            - secretRef:
                name: bitcomputer-secrets
          {{- /* OTel 주입과 JAVA_TOOL_OPTIONS 병합은 _observability.tpl 참고 */}}
          {{- $env := include "bitcomputer.appEnv" (dict "name" $name "app" $app "root" $root) }}
          {{- if $env }}
          env:
            {{- $env | nindent 12 }}
          {{- end }}
          {{- with $app.probes }}
          {{- if .startup }}
          startupProbe:
            httpGet:
              path: {{ .startup.path }}
              port: http
            periodSeconds: {{ .startup.periodSeconds | default 10 }}
            failureThreshold: {{ .startup.failureThreshold | default 3 }}
          {{- end }}
          {{- if .readiness }}
          readinessProbe:
            httpGet:
              path: {{ .readiness.path }}
              port: http
            periodSeconds: {{ .readiness.periodSeconds | default 10 }}
            {{- if .readiness.failureThreshold }}
            failureThreshold: {{ .readiness.failureThreshold }}
            {{- end }}
            {{- if .readiness.timeoutSeconds }}
            timeoutSeconds: {{ .readiness.timeoutSeconds }}
            {{- end }}
          {{- end }}
          {{- if .liveness }}
          livenessProbe:
            httpGet:
              path: {{ .liveness.path }}
              port: http
            periodSeconds: {{ .liveness.periodSeconds | default 10 }}
            {{- if .liveness.failureThreshold }}
            failureThreshold: {{ .liveness.failureThreshold }}
            {{- end }}
          {{- end }}
          {{- end }}
          {{- if or $app.volumes $certificateStorage }}
          volumeMounts:
            {{- range $app.volumes }}
            - name: {{ .name }}
              mountPath: {{ .mountPath }}
            {{- end }}
            {{- if $certificateStorage }}
            - name: certificates
              mountPath: /app/certificates
            {{- end }}
          {{- end }}
          {{- if $app.preStopSleepSeconds }}
          # 종료 신호보다 먼저 잠깐 잔다. 그 사이 엔드포인트에서 빠진 파드를 ALB 가
          # 대상에서 빼고, 이미 들어온 요청은 계속 처리된다. k8s 내장 sleep 이라
          # 이미지에 sleep 바이너리가 없어도 된다.
          lifecycle:
            preStop:
              sleep:
                seconds: {{ $app.preStopSleepSeconds }}
          {{- end }}
          resources:
            {{- toYaml $app.resources | nindent 12 }}
      {{- if or $app.volumes $certificateStorage }}
      volumes:
        {{- range $app.volumes }}
        - name: {{ .name }}
          {{- if .claim }}
          persistentVolumeClaim:
            claimName: {{ .claim }}
          {{- else }}
          emptyDir: {}
          {{- end }}
        {{- end }}
        {{- if $certificateStorage }}
        - name: certificates
          persistentVolumeClaim:
            claimName: certificates-storage
        {{- end }}
      {{- end }}
{{- if $hpaEnabled }}
---
# CPU 사용률 기준 HPA. 설계 문서 0 절: "파드 스케일 - HPA CPU 70%".
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ $name }}
  namespace: {{ $ns }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ $name }}
  minReplicas: {{ $app.autoscaling.min | default 1 }}
  maxReplicas: {{ $app.autoscaling.max }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ $app.autoscaling.cpu | default 70 }}
{{- end }}
{{- if $app.pdb }}
---
# 노드를 비울 때(Karpenter 통합·drift, 노드 그룹 롤링) 한 번에 쫓아낼 수 있는
# 파드 수를 막는다. Deployment 롤링 배포에는 관여하지 않는다.
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ $name }}
  namespace: {{ $ns }}
  labels:
    {{- $labels | nindent 4 }}
spec:
  minAvailable: {{ $app.pdb.minAvailable }}
  selector:
    matchLabels:
      {{- $selector | nindent 6 }}
{{- end }}
{{- end -}}
