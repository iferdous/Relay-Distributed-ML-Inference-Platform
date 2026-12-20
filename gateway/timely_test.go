package gateway

import "testing"

func TestTimelyCountsOnlySuccessfulGatewayCompletions(t *testing.T) {
	m := newMetrics()
	m.finish(200, "success", .250)
	m.finish(200, "success", .251)
	m.finish(429, "busy", .001)
	families, err := m.registry.Gather()
	if err != nil {
		t.Fatal(err)
	}
	for _, family := range families {
		if family.GetName() == "relay_gateway_timely_successes_total" && family.Metric[0].GetCounter().GetValue() == 1 {
			return
		}
	}
	t.Fatal("expected one timely successful completion")
}
