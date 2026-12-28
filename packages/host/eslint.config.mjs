/*
 * ЧТО: Конфигурация ESLint — статического анализатора кода.
 * ЗАЧЕМ: Находит баги и плохие практики ДО запуска кода. Ошибки подсвечиваются в IDE.
 * КТО ИСПОЛЬЗУЕТ: ESLint при `npm run lint`, IDE в реальном времени.
 *
 * ИСПОЛЬЗУЕМЫЕ ПЛАГИНЫ:
 *
 * @electron-toolkit/eslint-config-ts
 *   - Правила для TypeScript: неиспользуемые переменные, any-типы, и т.д.
 *
 * @eslint-react/eslint-plugin
 *   - Правила для React: корректность JSX, key в списках, правила хуков и их зависимостей
 *   - recommended-typescript — набор для TypeScript и нового JSX-рантайма
 *
 *
 * eslint-plugin-react-refresh
 *   - Правила для Vite HMR: компоненты должны быть экспортированы правильно
 *   - Без этого Hot Module Replacement может не работать
 *
 * @electron-toolkit/eslint-config-prettier
 *   - Отключает правила ESLint, конфликтующие с Prettier
 *   - Prettier занимается форматированием, ESLint — логикой
 *
 * ДОКУМЕНТАЦИЯ: https://eslint.org/docs/latest/use/configure/
 */
import { defineConfig } from 'eslint/config'
import tseslint from '@electron-toolkit/eslint-config-ts'
import eslintConfigPrettier from '@electron-toolkit/eslint-config-prettier'
import eslintReact from '@eslint-react/eslint-plugin'
import eslintPluginReactRefresh from 'eslint-plugin-react-refresh'

export default defineConfig(
  { ignores: ['**/node_modules', '**/dist', '**/out', '**/*.cjs'] },
  tseslint.configs.recommended,
  {
    files: ['**/*.{ts,tsx}'],
    ...eslintReact.configs['recommended-typescript']
  },
  {
    files: ['**/*.{ts,tsx}'],
    plugins: {
      'react-refresh': eslintPluginReactRefresh
    },
    rules: {
      ...eslintPluginReactRefresh.configs.vite.rules
    }
  },
  eslintConfigPrettier
)
