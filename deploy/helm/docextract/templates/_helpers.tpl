{{/* Names */}}
{{- define "docextract.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "docextract.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "docextract.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "docextract.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "docextract.selectorLabels" -}}
app.kubernetes.io/name: {{ include "docextract.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "docextract.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{- define "docextract.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- include "docextract.fullname" . -}}
{{- end -}}
{{- end -}}

{{- define "docextract.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "docextract.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "docextract.localStorage" -}}
{{- if not .Values.config.storageUrl -}}true{{- end -}}
{{- end -}}

{{/* Environment shared by every container: the ConfigMap and the Secret. */}}
{{- define "docextract.envFrom" -}}
- configMapRef:
    name: {{ include "docextract.fullname" . }}
- secretRef:
    name: {{ include "docextract.secretName" . }}
{{- end -}}

{{/* Volumes: a writable /tmp (read-only root filesystem), llm.yaml, local storage. */}}
{{- define "docextract.volumes" -}}
- name: tmp
  emptyDir: {}
{{- if .Values.llmRouting }}
- name: llm-routing
  configMap:
    name: {{ include "docextract.fullname" . }}-llm
    items:
      - key: llm.yaml
        path: llm.yaml
{{- end }}
{{- if include "docextract.localStorage" . }}
- name: data
{{- if .Values.persistence.enabled }}
  persistentVolumeClaim:
    claimName: {{ .Values.persistence.existingClaim | default (printf "%s-data" (include "docextract.fullname" .)) }}
{{- else }}
  emptyDir: {}
{{- end }}
{{- end }}
{{- end -}}

{{- define "docextract.volumeMounts" -}}
- name: tmp
  mountPath: /tmp
{{- if .Values.llmRouting }}
- name: llm-routing
  mountPath: /config
  readOnly: true
{{- end }}
{{- if include "docextract.localStorage" . }}
- name: data
  mountPath: /data
{{- end }}
{{- end -}}

{{/* The API pods migrate the database before they start (`docextract migrate` holds a Postgres advisory lock, so
pods starting together take turns); workers and the scheduler wait until it is done. */}}
{{- define "docextract.migrate" -}}
- name: migrate
  image: {{ include "docextract.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  args: ["migrate"]
  envFrom:
    {{- include "docextract.envFrom" . | nindent 4 }}
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  volumeMounts:
    {{- include "docextract.volumeMounts" . | nindent 4 }}
  resources:
    {{- toYaml .Values.migrate.resources | nindent 4 }}
{{- end -}}

{{- define "docextract.waitForMigrations" -}}
- name: wait-for-migrations
  image: {{ include "docextract.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["sh", "-c", "for i in $(seq 1 120); do docextract migrate --check && exit 0; sleep 5; done; exit 1"]
  envFrom:
    {{- include "docextract.envFrom" . | nindent 4 }}
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  volumeMounts:
    {{- include "docextract.volumeMounts" . | nindent 4 }}
  resources:
    requests: {cpu: 50m, memory: 128Mi}
    limits: {memory: 256Mi}
{{- end -}}

{{- define "docextract.metricsPort" -}}
{{- if .Values.config.metricsPort }}
- name: metrics
  containerPort: {{ .Values.config.metricsPort }}
  protocol: TCP
{{- end }}
{{- end -}}
