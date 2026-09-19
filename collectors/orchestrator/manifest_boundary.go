package logsagentexporter

import (
	"encoding/json"
	"errors"
	"strings"

	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
)

// A schema is a field allowlist. nil permits only a scalar, never an opaque
// object/array. Every nested object and every array element is projected again.
type objectSchema map[string]objectSchema

func scalars(names string) objectSchema {
	s := objectSchema{}
	for _, n := range strings.Fields(names) {
		s[n] = nil
	}
	return s
}
func extend(s objectSchema, extra objectSchema) objectSchema {
	out := objectSchema{}
	for k, v := range s {
		out[k] = v
	}
	for k, v := range extra {
		out[k] = v
	}
	return out
}

var serviceLabels = scalars("tags.datadoghq.com/env tags.datadoghq.com/service tags.datadoghq.com/version app.kubernetes.io/name app.kubernetes.io/instance app.kubernetes.io/component app.kubernetes.io/part-of kubernetes.io/hostname topology.kubernetes.io/region topology.kubernetes.io/zone node.kubernetes.io/instance-type")
var objectMetadata = extend(scalars("name namespace uid resourceVersion generation creationTimestamp deletionTimestamp"), objectSchema{
	"labels":          serviceLabels,
	"ownerReferences": scalars("apiVersion kind name uid controller blockOwnerDeletion"),
})
var quantities = scalars("cpu memory pods ephemeral-storage")
var containerSpec = extend(scalars("name image"), objectSchema{"resources": {"requests": quantities, "limits": quantities}})
var podSpec = extend(scalars("nodeName hostname subdomain serviceAccountName restartPolicy priorityClassName"), objectSchema{"containers": containerSpec, "initContainers": containerSpec, "ephemeralContainers": containerSpec})
var conditions = scalars("type status lastTransitionTime lastProbeTime observedGeneration")
var containerState = objectSchema{"running": scalars("startedAt"), "waiting": {}, "terminated": scalars("exitCode signal startedAt finishedAt containerID")}
var containerStatus = extend(scalars("name image imageID containerID ready started restartCount"), objectSchema{"state": containerState, "lastState": containerState})
var podStatus = extend(scalars("phase podIP hostIP startTime qosClass"), objectSchema{"conditions": conditions, "podIPs": scalars("ip"), "hostIPs": scalars("ip"), "containerStatuses": containerStatus, "initContainerStatuses": containerStatus, "ephemeralContainerStatuses": containerStatus})
var podTemplate = objectSchema{"metadata": objectMetadata, "spec": podSpec}
var workloadSpec = extend(scalars("replicas minReadySeconds serviceName podManagementPolicy"), objectSchema{"template": podTemplate, "selector": {"matchLabels": serviceLabels}})
var workloadStatus = extend(scalars("observedGeneration replicas readyReplicas availableReplicas unavailableReplicas updatedReplicas currentReplicas currentNumberScheduled desiredNumberScheduled numberReady numberAvailable numberUnavailable updatedNumberScheduled numberMisscheduled"), objectSchema{"conditions": conditions})
var kindSchemas = map[string]objectSchema{
	"Pod":                     {"spec": podSpec, "status": podStatus},
	"Node":                    {"spec": scalars("providerID unschedulable"), "status": {"capacity": quantities, "allocatable": quantities, "conditions": conditions, "addresses": scalars("type address"), "nodeInfo": scalars("machineID systemUUID bootID kernelVersion osImage containerRuntimeVersion kubeletVersion kubeProxyVersion operatingSystem architecture")}},
	"Namespace":               {"status": scalars("phase")},
	"Deployment":              {"spec": workloadSpec, "status": workloadStatus},
	"ReplicaSet":              {"spec": workloadSpec, "status": workloadStatus},
	"DaemonSet":               {"spec": workloadSpec, "status": workloadStatus},
	"StatefulSet":             {"spec": workloadSpec, "status": workloadStatus},
	"HorizontalPodAutoscaler": {"spec": {"minReplicas": nil, "maxReplicas": nil, "scaleTargetRef": scalars("apiVersion kind name")}, "status": extend(scalars("observedGeneration lastScaleTime currentReplicas desiredReplicas"), objectSchema{"conditions": conditions})},
}

func projectObject(raw map[string]interface{}, schema objectSchema) map[string]interface{} {
	out := map[string]interface{}{}
	for key, child := range schema {
		value, exists := raw[key]
		if !exists {
			continue
		}
		if child == nil {
			switch value.(type) {
			case string, bool, float64, json.Number:
				out[key] = value
			}
			continue
		}
		switch v := value.(type) {
		case map[string]interface{}:
			out[key] = projectObject(v, child)
		case []interface{}:
			projected := []interface{}{}
			for _, entry := range v {
				if m, ok := entry.(map[string]interface{}); ok {
					projected = append(projected, projectObject(m, child))
				}
			}
			out[key] = projected
		}
	}
	return out
}

func minimizeBody(body string) (string, error) {
	reject := func() (string, error) { return "", rejectObjectManifest() }
	var raw map[string]interface{}
	if json.Unmarshal([]byte(body), &raw) != nil || raw == nil {
		return reject()
	}
	object := raw
	event := ""
	if wrapped, exists := raw["object"]; exists {
		var ok bool
		object, ok = wrapped.(map[string]interface{})
		if !ok {
			return reject()
		}
		event, ok = raw["type"].(string)
		if !ok || (event != "ADDED" && event != "MODIFIED" && event != "DELETED") {
			return reject()
		}
	}
	kind, _ := object["kind"].(string)
	schema, ok := kindSchemas[kind]
	if !ok {
		return reject()
	}
	api, _ := object["apiVersion"].(string)
	expected := "v1"
	if kind == "Deployment" || kind == "ReplicaSet" || kind == "DaemonSet" || kind == "StatefulSet" {
		expected = "apps/v1"
	}
	if kind == "HorizontalPodAutoscaler" {
		expected = "autoscaling/v2"
	}
	if api != expected {
		return reject()
	}
	metadata, ok := object["metadata"].(map[string]interface{})
	if !ok {
		return reject()
	}
	for _, key := range []string{"uid", "name", "resourceVersion"} {
		if v, ok := metadata[key].(string); !ok || v == "" {
			return reject()
		}
	}
	safe := projectObject(object, extend(schema, objectSchema{"apiVersion": nil, "kind": nil, "metadata": objectMetadata}))
	if event != "" {
		safe = map[string]interface{}{"type": event, "object": safe}
	}
	encoded, err := json.Marshal(safe)
	if err != nil {
		return reject()
	}
	return string(encoded), nil
}

func rejectObjectManifest() error {
	return consumererror.NewPermanent(errors.New("object manifest rejected by privacy boundary"))
}

func filterAttributes(attrs pcommon.Map) {
	attrs.RemoveIf(func(k string, v pcommon.Value) bool {
		switch k {
		case "k8s.cluster.name", "k8s.cluster.uid", "service.name", "service.version", "deployment.environment.name":
			return v.Type() != pcommon.ValueTypeStr
		}
		return true
	})
}

// Copy first: exporter retries retain the original immutable pdata batch.
func minimizeObjectLogs(ld plog.Logs) (plog.Logs, error) {
	safe := plog.NewLogs()
	ld.CopyTo(safe)
	var boundaryErr error
	for i := 0; i < safe.ResourceLogs().Len(); i++ {
		resource := safe.ResourceLogs().At(i)
		filterAttributes(resource.Resource().Attributes())
		resource.SetSchemaUrl("")
		for j := 0; j < resource.ScopeLogs().Len(); j++ {
			scope := resource.ScopeLogs().At(j)
			scope.Scope().Attributes().Clear()
			scope.Scope().SetVersion("")
			scope.SetSchemaUrl("")
			scope.LogRecords().RemoveIf(func(record plog.LogRecord) bool {
				body, err := minimizeBody(record.Body().AsString())
				if err != nil {
					boundaryErr = err
					return true
				}
				record.Body().SetStr(body)
				filterAttributes(record.Attributes())
				return false
			})
		}
	}
	return safe, boundaryErr
}
