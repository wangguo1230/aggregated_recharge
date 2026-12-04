<template>
  <div class="page-shell user-shell">
    <div class="user-layout">
      <!-- 左侧主导航 -->
      <aside class="user-sidebar">
        <div class="user-brand">
          <span class="user-brand__mark"><BrandLogo /></span>
          <div>
            <p class="eyebrow">10666 SMS</p>
            <strong>{{ t('app.brandName') }}</strong>
          </div>
        </div>

        <nav class="user-rail" :aria-label="t('app.brandName')">
          <RouterLink to="/sms" custom v-slot="{ href, navigate }">
            <a
              :href="href"
              class="user-rail__item user-rail__item--active"
              @click="navigate"
            >
              <span class="user-rail__icon">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <rect x="6.5" y="3" width="11" height="18" rx="2.4" fill="none" stroke="currentColor" stroke-width="2" />
                  <path d="M10 18 H14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
                </svg>
              </span>
              <span class="user-rail__text"><span>{{ t('app.sms.title') }}</span><small>{{ t('app.sms.sub') }}</small></span>
            </a>
          </RouterLink>
        </nav>
      </aside>

      <!-- 右侧主体 -->
      <div class="user-body">
        <header class="user-topbar">
          <div class="lang-switch" role="group" :aria-label="t('lang.label')">
            <button type="button" :class="{ 'is-active': locale === 'zh' }" @click="changeLang('zh')">中文</button>
            <button type="button" :class="{ 'is-active': locale === 'en' }" @click="changeLang('en')">EN</button>
          </div>

          <p class="eyebrow">{{ t('app.pages.sms.eyebrow') }}</p>
          <h1>{{ t('app.pages.sms.title') }}</h1>
          <p class="user-topbar__desc">{{ t('app.pages.sms.desc') }}</p>
        </header>
        <main class="user-main">
          <RouterView />
        </main>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import BrandLogo from './components/BrandLogo.vue';
import { setLocale, type AppLocale } from './i18n';

const { t, locale } = useI18n();

function changeLang(lang: AppLocale) {
  setLocale(lang);
}
</script>

<style scoped>
.user-topbar {
  position: relative;
}
.lang-switch {
  position: absolute;
  top: 0;
  right: 0;
  display: inline-flex;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  background: rgba(40, 103, 122, 0.08);
}
.lang-switch button {
  border: none;
  background: transparent;
  padding: 4px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  color: var(--recharge-muted);
  cursor: pointer;
  line-height: 1.4;
}
.lang-switch button.is-active {
  background: #fff;
  color: var(--recharge-blue);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
}
</style>
