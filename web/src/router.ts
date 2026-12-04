import { createRouter, createWebHistory } from 'vue-router';
import SmsView from './views/SmsView.vue';

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/sms' },
    { path: '/sms', name: 'sms', component: SmsView },
    { path: '/:pathMatch(.*)*', redirect: '/sms' },
  ],
});
