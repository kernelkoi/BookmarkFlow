import axios from 'axios'

export const api = axios.create({
  baseURL: '/api',
  timeout: 90000,
})

export interface BookmarkOut {
  id: number
  url: string
  title: string
  folder_id: number | null
  origin: string
  tags: string
  added_at: string
  updated_at: string
  is_dead: number
}

export interface FolderOut {
  id: number
  name: string
  parent_id: number | null
  path: string
  origin: string
  created_at: string
}