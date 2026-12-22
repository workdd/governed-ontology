{{- define "go.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "go.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "go.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{/* The settings of one graph as JSON: the chart's values, with those of its entry in `graphs` on top.
     Call with (dict "root" $ "entry" $entry). */}}
{{- define "go.graph" -}}
{{- $out := dict "name" (required "every entry of graphs needs a name" .entry.name) -}}
{{- range $k := list "load" "status" "audit" "prune" "neo4j" "memgraph" -}}
{{- $merged := deepCopy (index $.root.Values $k) -}}
{{- range $name, $v := (index $.entry $k | default dict) -}}{{- $_ := set $merged $name $v -}}{{- end -}}
{{- $_ := set $out $k $merged -}}
{{- end -}}
{{- $_ := set $out "timeZone" (.entry.timeZone | default .root.Values.timeZone) -}}
{{- $_ := set $out "secret" (required "set existingSecret to a Secret holding the DSNs and the API token" (.entry.existingSecret | default .root.Values.existingSecret)) -}}
{{- toJson $out -}}
{{- end -}}

{{/* Name of a graph's CronJob, at most 52 characters. With `graphs`, the graph's name is in it, with a hash
     where the graph's or the release's name had to change to fit, so no two share one. */}}
{{- define "go.cronName" -}}
{{- if .root.Values.graphs -}}
{{- $slug := .graph | lower | replace "_" "-" | trunc 20 | trimSuffix "-" | trimPrefix "-" -}}
{{- if ne $slug .graph -}}{{- $slug = printf "%s-%s" $slug (.graph | sha256sum | trunc 6) -}}{{- end -}}
{{- $full := include "go.fullname" .root -}}
{{- if gt (len $full) 17 -}}{{- $full = printf "%s-%s" ($full | trunc 10 | trimSuffix "-") ($full | sha256sum | trunc 6) -}}{{- end -}}
{{- printf "%s-%s-%s" $full .part $slug -}}
{{- else -}}
{{- printf "%s-%s" (include "go.fullname" .root) .part -}}
{{- end -}}
{{- end -}}

{{/* Where the graph is, for a store outside PostgreSQL. Logins come from the Secret. */}}
{{- define "go.storeEnv" -}}
{{- $g := . -}}
{{- range $store := list "neo4j" "memgraph" -}}
{{- $s := index $g $store -}}
{{- if $s.uri }}
{{- $prefix := printf "GOVERNED_ONTOLOGY_%s" (upper $store) }}
- name: {{ $prefix }}_URI
  value: {{ $s.uri | quote }}
{{- with $s.database }}
- name: {{ $prefix }}_DATABASE
  value: {{ . | quote }}
{{- end }}
{{- range $key := list "USER" "PASSWORD" }}
- name: {{ $prefix }}_{{ $key }}
  valueFrom: {secretKeyRef: {name: {{ $g.secret }}, key: {{ $prefix }}_{{ $key }}}}
{{- end }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "go.podCommon" -}}
automountServiceAccountToken: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
securityContext: {{ toYaml .Values.podSecurityContext | nindent 2 }}
{{- with .Values.nodeSelector }}
nodeSelector: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity: {{ toYaml . | nindent 2 }}
{{- end }}
{{- end -}}
