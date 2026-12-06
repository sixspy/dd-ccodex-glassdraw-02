(function (global) {
  const { defineComponent, ref, onMounted, h } = Vue;

  const ShippingView = defineComponent({
    name: "ShippingView",
    setup() {
      const lots = ref([]);
      const stress = ref(70);
      const outCount = ref(48);
      const sampleGaugeId = ref(3);
      const wallMm = ref(1.31);
      const selectedId = ref(1);
      const err = ref("");
      const ok = ref("");

      async function load() {
        const res = await GlassApi.shipping.lots();
        lots.value = res.items || [];
      }

      function sealLabel(state) {
        if (state === "sealed") return "已盖（章册有行）";
        if (state === "blocked") return "样未回·禁止盖章";
        return "未盖";
      }

      function wallSource(l) {
        if (l.wall_source != null) {
          return l.wall_source + " mm" + (l.seal_sample_tube_no ? "（" + l.seal_sample_tube_no + "）" : "");
        }
        if (l.blocked_sample_tube_no) return "—（" + l.blocked_sample_tube_no + " 未回）";
        return "—";
      }

      function sealClass(state) {
        if (state === "sealed") return "badge ok";
        if (state === "blocked") return "badge err";
        return "badge";
      }

      async function doStress() {
        err.value = "";
        try {
          await GlassApi.shipping.stress(selectedId.value, stress.value);
          ok.value = "应力快测已登记";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function doStamp() {
        err.value = "";
        try {
          await GlassApi.shipping.stamp(
            selectedId.value,
            stress.value,
            Number(sampleGaugeId.value),
            Number(wallMm.value)
          );
          ok.value = "出窑合格章已盖";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function alignOut() {
        err.value = "";
        try {
          await GlassApi.shipping.outCount(selectedId.value, outCount.value);
          ok.value = "出窑支数已对齐";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      onMounted(load);

      return function render() {
        return h("div", {}, [
          h("h2", { class: "page-title" }, "出窑合格"),
          err.value ? h("div", { class: "alert error" }, err.value) : null,
          ok.value ? h("div", { class: "alert ok" }, ok.value) : null,
          h("div", { class: "card" }, [
            h("h3", {}, "合格章与应力联检"),
            h("label", {}, "批次 ID"),
            h("input", {
              type: "number",
              value: selectedId.value,
              onInput: function (e) {
                selectedId.value = Number(e.target.value);
              },
            }),
            h("label", {}, "应力 MPa"),
            h("input", {
              type: "number",
              value: stress.value,
              onInput: function (e) {
                stress.value = Number(e.target.value);
              },
            }),
            h("label", {}, "回样单号（测厚联检 ID）"),
            h("input", {
              type: "number",
              value: sampleGaugeId.value,
              onInput: function (e) {
                sampleGaugeId.value = Number(e.target.value);
              },
            }),
            h("label", {}, "回样实测壁厚 mm"),
            h("input", {
              type: "number",
              step: "0.01",
              value: wallMm.value,
              onInput: function (e) {
                wallMm.value = Number(e.target.value);
              },
            }),
            h("label", {}, "出窑支数"),
            h("input", {
              type: "number",
              value: outCount.value,
              onInput: function (e) {
                outCount.value = Number(e.target.value);
              },
            }),
            h("div", { class: "toolbar" }, [
              h("button", { class: "secondary", onClick: doStress }, "登记应力"),
              h("button", { onClick: alignOut }, "对齐支数"),
              h("button", { onClick: doStamp }, "盖合格章"),
            ]),
          ]),
          h("div", { class: "card" }, [
            h(
              "table",
              { class: "data" },
              h("thead", {}, [
                h("tr", {}, [
                  h("th", {}, "批次"),
                  h("th", {}, "入窑"),
                  h("th", {}, "出窑"),
                  h("th", {}, "应力"),
                  h("th", {}, "章印状态"),
                  h("th", {}, "壁厚来源"),
                  h("th", {}, "状态"),
                ]),
              ]),
              h(
                "tbody",
                {},
                lots.value.map(function (l) {
                  return h("tr", { key: l.id }, [
                    h("td", {}, l.lot_code),
                    h("td", {}, l.in_tube_count),
                    h("td", {}, l.out_tube_count != null ? l.out_tube_count : "—"),
                    h("td", {}, l.stress_checked ? "已检" : "未检"),
                    h(
                      "td",
                      {},
                      h("span", { class: sealClass(l.stamp_state) }, sealLabel(l.stamp_state))
                    ),
                    h("td", {}, wallSource(l)),
                    h("td", {}, l.ship_status),
                  ]);
                })
              )
            ),
          ]),
        ]);
      };
    },
  });

  global.GlassShippingView = ShippingView;
})(window);