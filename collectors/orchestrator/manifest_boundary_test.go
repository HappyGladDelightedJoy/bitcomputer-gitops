package logsagentexporter

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	agentmodel "github.com/DataDog/agent-payload/v5/process"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.uber.org/zap"
)

func fixtureLogs(bodies ...string) plog.Logs {
	ld := plog.NewLogs()
	r := ld.ResourceLogs().AppendEmpty()
	r.Resource().Attributes().PutStr("k8s.cluster.name", "test-cluster")
	r.Resource().Attributes().PutStr("k8s.cluster.uid", "cluster-uid")
	r.Resource().Attributes().PutStr("arbitrary", "SYNTHETIC_SECRET")
	s := r.ScopeLogs().AppendEmpty()
	s.Scope().SetName("github.com/open-telemetry/opentelemetry-collector-contrib/receiver/k8sobjectsreceiver")
	for _, body := range bodies {
		l := s.LogRecords().AppendEmpty()
		l.Body().SetStr(body)
		l.Attributes().PutStr("arbitrary", "SYNTHETIC_SECRET")
	}
	return ld
}

func TestHostmapNestedTemplatesAndWatch(t *testing.T) {
	for _, kind := range []string{"Deployment", "ReplicaSet", "DaemonSet", "StatefulSet"} {
		t.Run(kind, func(t *testing.T) {
			var pod map[string]interface{}
			if err := json.Unmarshal([]byte(fixturePod), &pod); err != nil {
				t.Fatal(err)
			}
			spec := pod["spec"].(map[string]interface{})
			spec["initContainers"] = spec["containers"]
			spec["ephemeralContainers"] = spec["containers"]
			object := map[string]interface{}{"apiVersion": "apps/v1", "kind": kind, "metadata": pod["metadata"], "spec": map[string]interface{}{"replicas": 3, "template": map[string]interface{}{"metadata": pod["metadata"], "spec": spec}}}
			raw, _ := json.Marshal(map[string]interface{}{"type": "DELETED", "object": object, "extra": "SYNTHETIC_SECRET"})
			safe, err := minimizeBody(string(raw))
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(safe, "SYNTHETIC_SECRET") || strings.Contains(safe, `"env"`) || strings.Contains(safe, `"args"`) {
				t.Fatal("nested sensitive fields retained")
			}
			for _, want := range []string{`"initContainers"`, `"ephemeralContainers"`, `"nodeName":"node-a"`, `"type":"DELETED"`, `"tags.datadoghq.com/service":"api"`, `"cpu":"100m"`} {
				if !strings.Contains(safe, want) {
					t.Errorf("missing %s", want)
				}
			}
		})
	}
}

func TestHostmapMixedBatchKeepsValidObjects(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { calls++; w.WriteHeader(202) }))
	defer server.Close()
	ld := fixtureLogs(fixturePod, `{"kind":"ConfigMap","data":{"secret":"SYNTHETIC_SECRET"}}`)
	err := hostmapExporter(server.URL).consumeK8sObjects(context.Background(), ld)
	if err == nil || !consumererror.IsPermanent(err) {
		t.Fatalf("expected permanent rejection, got %v", err)
	}
	if calls != 1 {
		t.Fatalf("valid sibling not sent: %d", calls)
	}
	if !strings.Contains(ld.ResourceLogs().At(0).ScopeLogs().At(0).LogRecords().At(0).Body().Str(), "SYNTHETIC_SECRET") {
		t.Fatal("mutated original retry batch")
	}
}

func TestHostmapRejectForeignScope(t *testing.T) {
	ld := fixtureLogs(fixturePod)
	ld.ResourceLogs().At(0).ScopeLogs().At(0).Scope().SetName("application")
	err := hostmapExporter("http://127.0.0.1:1").ConsumeLogs(context.Background(), ld)
	if err == nil || !consumererror.IsPermanent(err) {
		t.Fatalf("foreign scope not permanently rejected: %v", err)
	}
}

func TestHostmapForeignScopeCannotCancelValidRetry(t *testing.T) {
	calls := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if calls == 1 {
			w.WriteHeader(503)
		} else {
			w.WriteHeader(202)
		}
	}))
	defer server.Close()
	ld := fixtureLogs(fixturePod)
	foreign := ld.ResourceLogs().At(0).ScopeLogs().AppendEmpty()
	foreign.Scope().SetName("application")
	foreign.LogRecords().AppendEmpty().Body().SetStr("SYNTHETIC_SECRET")
	e := hostmapExporter(server.URL)
	err := e.ConsumeLogs(context.Background(), ld)
	if err == nil || consumererror.IsPermanent(err) {
		t.Fatalf("HTTP failure must remain retryable: %v", err)
	}
	err = e.ConsumeLogs(context.Background(), ld)
	if err == nil || !consumererror.IsPermanent(err) {
		t.Fatalf("successful sibling then permanent rejection expected: %v", err)
	}
	if calls != 2 {
		t.Fatalf("valid sibling retry never reached intake: %d", calls)
	}
}

const fixturePod = `{"apiVersion":"v1","kind":"Pod","metadata":{"uid":"pod-uid","name":"pod","namespace":"ns","resourceVersion":"1","annotations":{"secret":"SYNTHETIC_SECRET"},"labels":{"tags.datadoghq.com/service":"api","secret":"SYNTHETIC_SECRET"}},"spec":{"nodeName":"node-a","containers":[{"name":"api","image":"image:v1","env":[{"name":"PASSWORD","value":"SYNTHETIC_SECRET"}],"args":["SYNTHETIC_SECRET"],"resources":{"requests":{"cpu":"100m"}}}]},"status":{"phase":"Running","message":"SYNTHETIC_SECRET"}}`
const fixtureNode = `{"apiVersion":"v1","kind":"Node","metadata":{"uid":"node-uid","name":"node-a","resourceVersion":"2"},"spec":{"providerID":"aws:///ap-northeast-2a/i-123"},"status":{"capacity":{"cpu":"4","memory":"16Gi"},"allocatable":{"cpu":"4","memory":"15Gi"},"nodeInfo":{"kubeletVersion":"v1.34.0"}}}`

func hostmapExporter(url string) *Exporter {
	return &Exporter{set: component.TelemetrySettings{Logger: zap.NewNop()}, orchestratorExporter: newOrchestratorExporter(OrchestratorConfig{Enabled: true, Endpoint: url, Key: "synthetic", Hostname: stubHostname{name: "gateway"}})}
}

func TestHostmapRetryAndWirePrivacy(t *testing.T) {
	attempts := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		attempts++
		raw, err := io.ReadAll(r.Body)
		if err != nil {
			t.Error(err)
			return
		}
		decoded, err := agentmodel.DecodeMessage(raw)
		if err != nil {
			t.Errorf("decode real zstd protobuf: %v", err)
			return
		}
		payload, ok := decoded.Body.(*agentmodel.CollectorManifest)
		if !ok {
			t.Errorf("unexpected body %T", decoded.Body)
			return
		}
		all, _ := json.Marshal(payload)
		if strings.Contains(string(all), "SYNTHETIC_SECRET") {
			t.Error("sensitive content reached Datadog payload")
		}
		if payload.ClusterName != "test-cluster" || payload.ClusterId != "cluster-uid" {
			t.Errorf("cluster identity lost: %s/%s", payload.ClusterName, payload.ClusterId)
		}
		foundPod, foundNode := false, false
		for _, m := range payload.Manifests {
			if m.Uid == "pod-uid" && m.NodeName == "node-a" {
				foundPod = true
			}
			if m.Uid == "node-uid" && strings.Contains(string(m.Content), "i-123") {
				foundNode = true
			}
		}
		if !foundPod || !foundNode {
			t.Error("Pod/Node association lost")
		}
		if attempts == 1 {
			w.WriteHeader(503)
		} else {
			w.WriteHeader(202)
		}
	}))
	defer server.Close()
	e := hostmapExporter(server.URL)
	var pod map[string]interface{}
	if err := json.Unmarshal([]byte(fixturePod), &pod); err != nil {
		t.Fatal(err)
	}
	spec := pod["spec"].(map[string]interface{})
	spec["initContainers"] = spec["containers"]
	spec["ephemeralContainers"] = spec["containers"]
	watchPod, _ := json.Marshal(map[string]interface{}{"type": "ADDED", "object": pod})
	deployment, _ := json.Marshal(map[string]interface{}{
		"apiVersion": "apps/v1", "kind": "Deployment",
		"metadata": map[string]interface{}{"name": "api", "uid": "deployment-uid", "resourceVersion": "3"},
		"spec":     map[string]interface{}{"template": map[string]interface{}{"metadata": pod["metadata"], "spec": spec}},
	})
	ld := fixtureLogs(string(watchPod), fixtureNode, string(deployment))
	if err := e.consumeK8sObjects(context.Background(), ld); err == nil {
		t.Error("503 must propagate to retry caller")
	}
	if err := e.consumeK8sObjects(context.Background(), ld); err != nil {
		t.Fatal(err)
	}
	if attempts != 2 {
		t.Fatalf("identical retry must reach HTTP: attempts=%d", attempts)
	}
}

func TestHostmapRejectInvalid(t *testing.T) {
	for _, body := range []string{`not-json`, `null`, `{"kind":"Secret","metadata":{"uid":"s"},"data":{"password":"SYNTHETIC_SECRET"}}`, `{"apiVersion":"v1","kind":"Pod","metadata":{}}`} {
		t.Run(body[:4], func(t *testing.T) {
			calls := 0
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { calls++; w.WriteHeader(202) }))
			defer server.Close()
			err := hostmapExporter(server.URL).consumeK8sObjects(context.Background(), fixtureLogs(body))
			if err == nil {
				t.Error("expected safe permanent error")
			}
			if err != nil && strings.Contains(err.Error(), "SYNTHETIC_SECRET") {
				t.Error("error contains raw data")
			}
			if calls != 0 {
				t.Error("invalid data reached intake")
			}
		})
	}
}
