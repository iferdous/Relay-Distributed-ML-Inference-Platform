package routing

import (
	"errors"
	"slices"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
)

// Target is a discovered network address bound to a model contract and pod identity.
type Target struct {
	Name, Address string
	Key           batcher.Key
}

type DialTarget func(Target) (Endpoint, func() error, error)

// Sync swaps membership atomically under the reservation lock. Removed replicas
// stop accepting reservations immediately, then drain their existing RPCs.
func (p *Pool) Sync(targets []Target, dial DialTarget) error {
	if len(targets) > 32 {
		return errors.New("discovery exceeds 32 replicas")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.ctx.Err() != nil {
		return p.ctx.Err()
	}
	previous := make(map[Target]*worker, len(p.workers))
	for _, w := range p.workers {
		previous[w.target] = w
	}
	next := make([]*worker, 0, len(targets))
	var created []*worker
	names := make(map[string]bool, len(targets))
	for _, target := range targets {
		if target.Name == "" || target.Address == "" || names[target.Name] {
			for _, w := range created {
				p.closeWorker(w)
			}
			return errors.New("invalid or duplicate discovered replica")
		}
		names[target.Name] = true
		if existing := previous[target]; existing != nil {
			next = append(next, existing)
			delete(previous, target)
			continue
		}
		endpoint, closeChannel, err := dial(target)
		if err != nil {
			for _, w := range created {
				p.closeWorker(w)
			}
			return err
		}
		w := &worker{Endpoint: endpoint, target: target, state: "probing", close: closeChannel}
		next, created = append(next, w), append(created, w)
	}
	if slices.Equal(next, p.workers) {
		return nil
	}
	p.workers = next
	if len(next) == 0 || p.cursor >= len(next) {
		p.cursor = 0
	}
	for _, w := range previous {
		w.retired = true
		w.stop()
		if w.active == 0 {
			p.closeWorker(w)
			continue
		}
		w.closeTimer = time.AfterFunc(time.Second, func() {
			p.mu.Lock()
			defer p.mu.Unlock()
			p.closeWorker(w)
		})
	}
	for _, w := range created {
		p.start(w)
	}
	p.notify()
	return nil
}

func (p *Pool) closeWorker(w *worker) {
	if w.closeTimer != nil {
		w.closeTimer.Stop()
	}
	if w.close != nil {
		_ = w.close()
		w.close = nil
	}
}
