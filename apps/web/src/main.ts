import { createApp } from "vue";

import App from "./App.vue";
import V45ReadView from "./views/V45ReadView.vue";
import "./style.css";

const leaf = /^\/v45\/(selection|research|review)(?:\/|\/index[.]html)?$/.exec(window.location.pathname)?.[1];
const surface = leaf === "research" ? "stock" : leaf;
const app = surface === "selection" || surface === "stock" || surface === "review"
  ? createApp(V45ReadView, { surface }) : createApp(App);
app.mount("#app");
