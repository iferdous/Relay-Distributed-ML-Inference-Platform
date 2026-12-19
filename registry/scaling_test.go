package registry

import (
	"testing"

	appsv1 "k8s.io/api/apps/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func TestTemplateReplacementRetainsHPAReplicaCount(t *testing.T) {
	current := &appsv1.Deployment{
		ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{replicaOwnerAnnotation: autoscalerOwner}},
		Spec:       appsv1.DeploymentSpec{Replicas: ptr(int32(4))},
	}
	controller := &Controller{WorkerImage: "new-worker", ToolsImage: "new-fetcher"}
	next := controller.deployment("worker", nil, Intent{Replicas: 1, Generation: 2})
	if err := preserveScale(current, next, false); err != nil {
		t.Fatal(err)
	}
	if *next.Spec.Replicas != 4 || next.Spec.Template.Spec.Containers[0].Image != "new-worker" ||
		next.Annotations[replicaOwnerAnnotation] != autoscalerOwner || next.Annotations[generationAnnotation] != "2" {
		t.Fatalf("template reconciliation changed ownership or target: %+v", next.Spec)
	}
	if err := preserveScale(current, next, true); err == nil {
		t.Fatal("retirement should require removing the HPA")
	}
	delete(current.Annotations, replicaOwnerAnnotation)
	fixed := controller.deployment("worker", nil, Intent{Replicas: 2})
	if err := preserveScale(current, fixed, false); err != nil || *fixed.Spec.Replicas != 2 {
		t.Fatal("registry did not resume fixed replica ownership")
	}
}
