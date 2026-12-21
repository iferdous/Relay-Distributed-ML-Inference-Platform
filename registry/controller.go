package registry

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"strconv"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/cluster"
	"github.com/jackc/pgx/v5"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	apiequality "k8s.io/apimachinery/pkg/api/equality"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/intstr"
	"k8s.io/client-go/kubernetes"
)

const managedBy = "relay-registry"
const generationAnnotation = "relay.dev/intent-generation"
const replicaOwnerAnnotation = "relay.dev/replica-owner"
const autoscalerOwner = "hpa"

type Controller struct {
	Registry                           *Registry
	Kube                               kubernetes.Interface
	Namespace, WorkerImage, ToolsImage string
	Log                                *slog.Logger
}

func ptr[T any](v T) *T { return &v }

func (c *Controller) Run(ctx context.Context) {
	for ctx.Err() == nil {
		if err := c.Cycle(ctx); err != nil && ctx.Err() == nil {
			c.Log.Warn("registry_reconcile_failed", "error", err)
		}
		select {
		case <-ctx.Done():
		case <-time.After(time.Second):
		}
	}
}

func (c *Controller) Cycle(ctx context.Context) error {
	read, cancel := context.WithTimeout(ctx, 4*time.Second)
	intents, err := c.Registry.Intents(read)
	cancel()
	if err != nil {
		return err
	}
	var failures []error
	for _, intent := range intents {
		call, stop := context.WithTimeout(ctx, 6*time.Second)
		err = c.reconcile(call, intent)
		stop()
		if err != nil {
			failures = append(failures, fmt.Errorf("%s/%s: %w", intent.Model, intent.Version, err))
		}
	}
	write, stop := context.WithTimeout(ctx, 4*time.Second)
	defer stop()
	failures = append(failures, c.Registry.expireObservations(write), c.publish(write))
	return errors.Join(failures...)
}

func (c *Controller) reconcile(ctx context.Context, intent Intent) error {
	return pgx.BeginFunc(ctx, c.Registry.DB, func(tx pgx.Tx) error {
		if err := lockModel(ctx, tx, intent.Model); err != nil {
			return err
		}
		var generation int64
		if err := tx.QueryRow(ctx, "SELECT generation FROM deployment_intents WHERE model=$1 AND version=$2",
			intent.Model, intent.Version).Scan(&generation); err != nil {
			return err
		}
		if generation != intent.Generation {
			return nil
		}
		dep, applyErr := c.ensure(ctx, intent)
		desired, owner := intent.Replicas, "registry"
		if dep != nil && dep.Spec.Replicas != nil {
			desired = int(*dep.Spec.Replicas)
			if dep.Annotations[replicaOwnerAnnotation] == autoscalerOwner {
				owner = autoscalerOwner
			}
		}
		ready, pending, condition, detail := 0, desired, "warming", ""
		switch {
		case applyErr != nil:
			condition, detail = "failed", "Kubernetes resource reconciliation failed"
			c.Log.Warn("worker_resources_failed", "model", intent.Model, "version", intent.Version, "error", applyErr)
		case dep.Status.ObservedGeneration < dep.Generation:
			condition = "pending"
		case intent.Retired:
			condition = "draining"
			if dep.Status.Replicas == 0 {
				condition = "retired"
			}
		default:
			ready = int(dep.Status.ReadyReplicas)
			pending = max(0, desired-ready)
			if ready >= desired && dep.Status.UpdatedReplicas >= int32(desired) {
				condition = "ready"
			} else if failure := c.podFailure(ctx, dep.Spec.Selector.MatchLabels); failure != "" {
				condition, detail = "failed", failure
			}
		}
		tag, err := tx.Exec(ctx, `INSERT INTO observed_deployments(model,version,generation,ready,pending,condition,detail,desired,replica_owner)
			VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(model,version) DO UPDATE
			SET generation=$3,ready=$4,pending=$5,condition=$6,detail=$7,desired=$8,replica_owner=$9,observed_at=now()
			WHERE observed_deployments.generation<=$3`,
			intent.Model, intent.Version, intent.Generation, ready, pending, condition, detail, desired, owner)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 0 && ready > 0 && !intent.Retired {
			_, err = tx.Exec(ctx, "INSERT INTO stable_routes(model,version) SELECT $1,$2 WHERE NOT EXISTS (SELECT 1 FROM stable_routes WHERE model=$1) ON CONFLICT(model) DO NOTHING", intent.Model, intent.Version)
		}
		return err
	})
}

func (c *Controller) publish(ctx context.Context) error {
	cms := c.Kube.CoreV1().ConfigMaps(c.Namespace)
	cm, err := cms.Get(ctx, cluster.SnapshotName, metav1.GetOptions{})
	if err != nil {
		return err
	}
	routes, err := c.Registry.Routes(ctx)
	if err != nil {
		return err
	}
	data, err := json.Marshal(routes)
	if err != nil {
		return err
	}
	if cm.Data["routes.json"] == string(data) {
		return nil
	}
	cm.Data = map[string]string{"routes.json": string(data)}
	_, err = cms.Update(ctx, cm, metav1.UpdateOptions{})
	return err
}

func ownerLabels(intent Intent) map[string]string {
	return map[string]string{
		"app.kubernetes.io/managed-by": managedBy, "relay.dev/role": "worker",
		"relay.dev/model": intent.Model, "relay.dev/version": intent.Version,
	}
}

func (c *Controller) ensure(ctx context.Context, intent Intent) (*appsv1.Deployment, error) {
	route := cluster.Route{Model: intent.Model, Version: intent.Version, Schema: 1, Width: 128}
	name := route.Service()
	labels := ownerLabels(intent)
	services := c.Kube.CoreV1().Services(c.Namespace)
	svc, err := services.Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		svc, err = services.Create(ctx, &corev1.Service{
			ObjectMeta: metav1.ObjectMeta{Name: name, Labels: labels},
			Spec: corev1.ServiceSpec{ClusterIP: corev1.ClusterIPNone, Selector: labels, Ports: []corev1.ServicePort{
				{Name: "grpc", Port: cluster.WorkerPort, TargetPort: intstr.FromInt(cluster.WorkerPort)},
			}},
		}, metav1.CreateOptions{})
	}
	if err != nil {
		return nil, err
	}
	if svc.Labels["app.kubernetes.io/managed-by"] != managedBy || svc.Spec.ClusterIP != corev1.ClusterIPNone ||
		!maps.Equal(svc.Spec.Selector, labels) || svc.Spec.PublishNotReadyAddresses ||
		len(svc.Spec.Ports) != 1 || svc.Spec.Ports[0].Name != "grpc" || svc.Spec.Ports[0].Port != cluster.WorkerPort ||
		svc.Spec.Ports[0].TargetPort.IntVal != cluster.WorkerPort {
		return nil, errors.New("worker discovery service conflicts with desired ownership or contract")
	}

	deployments := c.Kube.AppsV1().Deployments(c.Namespace)
	current, err := deployments.Get(ctx, name, metav1.GetOptions{})
	next := c.deployment(name, labels, intent)
	if apierrors.IsNotFound(err) {
		return deployments.Create(ctx, next, metav1.CreateOptions{})
	}
	if err != nil {
		return nil, err
	}
	if current.Labels["app.kubernetes.io/managed-by"] != managedBy || current.Spec.Selector == nil ||
		!maps.Equal(current.Spec.Selector.MatchLabels, labels) {
		return nil, errors.New("deployment name is owned by another workload")
	}
	oldGen, err := strconv.ParseInt(current.Annotations[generationAnnotation], 10, 64)
	if err != nil || oldGen > intent.Generation {
		return nil, errors.New("deployment has an invalid or newer intent generation")
	}
	if err := preserveScale(current, next, intent.Retired); err != nil {
		return nil, err
	}
	if oldGen == intent.Generation && current.Spec.Replicas != nil && *current.Spec.Replicas == *next.Spec.Replicas &&
		len(current.Spec.Template.Spec.Containers) == 1 && current.Spec.Template.Spec.Containers[0].Image == c.WorkerImage &&
		len(current.Spec.Template.Spec.InitContainers) == 1 && current.Spec.Template.Spec.InitContainers[0].Image == c.ToolsImage &&
		apiequality.Semantic.DeepEqual(current.Spec.Template.Spec.InitContainers[0].Resources, next.Spec.Template.Spec.InitContainers[0].Resources) &&
		current.Spec.Template.Annotations["relay.dev/bundle-digest"] == intent.Digest {
		return current, nil
	}
	next.ResourceVersion = current.ResourceVersion
	return deployments.Update(ctx, next, metav1.UpdateOptions{})
}

// Preserve the HPA's scale subresource value during template or generation
// changes. The Update resourceVersion rejects any concurrent change in scale.
func preserveScale(current, next *appsv1.Deployment, retiring bool) error {
	switch current.Annotations[replicaOwnerAnnotation] {
	case "":
		return nil
	case autoscalerOwner:
		if retiring {
			return errors.New("disable autoscaling before retiring the release")
		}
		if current.Spec.Replicas == nil {
			return errors.New("autoscaled deployment has no observed replica count")
		}
		next.Annotations[replicaOwnerAnnotation] = autoscalerOwner
		next.Spec.Replicas = ptr(*current.Spec.Replicas)
		return nil
	default:
		return errors.New("deployment has an unknown replica owner")
	}
}

func (c *Controller) deployment(name string, labels map[string]string, intent Intent) *appsv1.Deployment {
	locked := &corev1.SecurityContext{RunAsNonRoot: ptr(true), RunAsUser: ptr(int64(10001)), AllowPrivilegeEscalation: ptr(false),
		ReadOnlyRootFilesystem: ptr(true), Capabilities: &corev1.Capabilities{Drop: []corev1.Capability{"ALL"}}}
	mount := corev1.VolumeMount{Name: "artifact", MountPath: "/artifact"}
	probe := func(service string, threshold int32) *corev1.Probe {
		return &corev1.Probe{ProbeHandler: corev1.ProbeHandler{GRPC: &corev1.GRPCAction{Port: cluster.WorkerPort, Service: &service}},
			PeriodSeconds: 1, TimeoutSeconds: 1, FailureThreshold: threshold}
	}
	requests := corev1.ResourceList{corev1.ResourceCPU: resource.MustParse("250m"), corev1.ResourceMemory: resource.MustParse("450Mi")}
	limits := corev1.ResourceList{corev1.ResourceCPU: resource.MustParse("2"), corev1.ResourceMemory: resource.MustParse("1536Mi")}
	return &appsv1.Deployment{
		ObjectMeta: metav1.ObjectMeta{Name: name, Labels: labels, Annotations: map[string]string{generationAnnotation: strconv.FormatInt(intent.Generation, 10)}},
		Spec: appsv1.DeploymentSpec{
			Replicas: ptr(int32(intent.Replicas)), RevisionHistoryLimit: ptr(int32(2)), ProgressDeadlineSeconds: ptr(int32(90)),
			Selector: &metav1.LabelSelector{MatchLabels: labels},
			Strategy: appsv1.DeploymentStrategy{Type: appsv1.RollingUpdateDeploymentStrategyType, RollingUpdate: &appsv1.RollingUpdateDeployment{
				MaxUnavailable: ptr(intstr.FromInt(0)), MaxSurge: ptr(intstr.FromInt(1)),
			}},
			Template: corev1.PodTemplateSpec{
				ObjectMeta: metav1.ObjectMeta{Labels: labels, Annotations: map[string]string{"relay.dev/bundle-digest": intent.Digest}},
				Spec: corev1.PodSpec{
					ServiceAccountName: "relay-worker", AutomountServiceAccountToken: ptr(false), TerminationGracePeriodSeconds: ptr(int64(10)),
					SecurityContext: &corev1.PodSecurityContext{FSGroup: ptr(int64(10001)), SeccompProfile: &corev1.SeccompProfile{Type: corev1.SeccompProfileTypeRuntimeDefault}},
					Volumes:         []corev1.Volume{{Name: "artifact", VolumeSource: corev1.VolumeSource{EmptyDir: &corev1.EmptyDirVolumeSource{SizeLimit: ptr(resource.MustParse("900Mi"))}}}},
					InitContainers: []corev1.Container{{
						Name: "fetch-model", Image: c.ToolsImage, ImagePullPolicy: corev1.PullIfNotPresent, SecurityContext: locked, VolumeMounts: []corev1.VolumeMount{mount},
						Args:    []string{"fetch", "--digest", intent.Digest, "--output", "/artifact/model"},
						EnvFrom: []corev1.EnvFromSource{{SecretRef: &corev1.SecretEnvSource{LocalObjectReference: corev1.LocalObjectReference{Name: "relay-artifact-reader"}}}},
						Resources: corev1.ResourceRequirements{Requests: corev1.ResourceList{corev1.ResourceCPU: resource.MustParse("100m"), corev1.ResourceMemory: resource.MustParse("128Mi")},
							Limits: corev1.ResourceList{corev1.ResourceCPU: resource.MustParse("1"), corev1.ResourceMemory: resource.MustParse("640Mi")}},
					}},
					Containers: []corev1.Container{{
						Name: "inference", Image: c.WorkerImage, ImagePullPolicy: corev1.PullIfNotPresent, SecurityContext: locked,
						Command: []string{"python", "-m", "worker.grpc_service"},
						Args: []string{"--bundle", "/artifact/model", "--manifest", "/artifact/model/manifest.json", "--model", intent.Model,
							"--version", intent.Version, "--host", "0.0.0.0", "--threads", "2", "--concurrency", "2",
							"--max-batch-size", "4", "--drain-notice-ms", "350", "--fail-on-load"},
						VolumeMounts: []corev1.VolumeMount{{Name: mount.Name, MountPath: mount.MountPath, ReadOnly: true}},
						Ports:        []corev1.ContainerPort{{Name: "grpc", ContainerPort: cluster.WorkerPort}, {Name: "metrics", ContainerPort: 9091}},
						StartupProbe: probe("relay.liveness", 45), LivenessProbe: probe("relay.liveness", 4),
						ReadinessProbe: probe("relay.v1.Inference", 1),
						Resources:      corev1.ResourceRequirements{Requests: requests, Limits: limits},
					}},
				},
			},
		},
	}
}

func (c *Controller) podFailure(ctx context.Context, labels map[string]string) string {
	pods, err := c.Kube.CoreV1().Pods(c.Namespace).List(ctx, metav1.ListOptions{
		LabelSelector: metav1.FormatLabelSelector(&metav1.LabelSelector{MatchLabels: labels}),
	})
	if err != nil {
		return ""
	}
	for _, pod := range pods.Items {
		if pod.DeletionTimestamp != nil {
			continue
		}
		for _, group := range [][]corev1.ContainerStatus{pod.Status.InitContainerStatuses, pod.Status.ContainerStatuses} {
			for _, state := range group {
				if wait := state.State.Waiting; wait != nil {
					switch wait.Reason {
					case "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError", "RunContainerError":
						return state.Name + ": " + wait.Reason
					}
				}
				if terminated := state.State.Terminated; terminated != nil && terminated.ExitCode != 0 {
					return state.Name + ": exited with code " + strconv.Itoa(int(terminated.ExitCode))
				}
			}
		}
	}
	return ""
}
