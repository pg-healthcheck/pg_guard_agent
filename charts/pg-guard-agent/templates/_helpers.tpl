{{/*
Expand the name of the chart.
*/}}
{{- define "pg-guard-agent.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "pg-guard-agent.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "pg-guard-agent.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "pg-guard-agent.labels" -}}
helm.sh/chart: {{ include "pg-guard-agent.chart" . }}
{{ include "pg-guard-agent.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "pg-guard-agent.selectorLabels" -}}
app.kubernetes.io/name: {{ include "pg-guard-agent.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "pg-guard-agent.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "pg-guard-agent.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Get the agent key secret name
*/}}
{{- define "pg-guard-agent.agentKeySecretName" -}}
{{- if .Values.agent.existingSecret }}
{{- .Values.agent.existingSecret }}
{{- else }}
{{- include "pg-guard-agent.fullname" . }}
{{- end }}
{{- end }}

{{/*
Get the PostgreSQL password secret name
*/}}
{{- define "pg-guard-agent.pgPasswordSecretName" -}}
{{- if .Values.postgresql.existingSecret }}
{{- .Values.postgresql.existingSecret }}
{{- else }}
{{- include "pg-guard-agent.fullname" . }}
{{- end }}
{{- end }}
