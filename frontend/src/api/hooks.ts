import { useQuery } from '@tanstack/react-query'
import { api } from './client'

export const useDashboard = () => useQuery({ queryKey: ['dashboard'], queryFn: api.dashboard })

export const useLossLayer = () => useQuery({ queryKey: ['layers', 'loss'], queryFn: api.lossLayer })

export const useCase = (id: string) =>
  useQuery({ queryKey: ['case', id], queryFn: () => api.case(id) })

export const useJourney = (id: string) =>
  useQuery({ queryKey: ['case', id, 'journey'], queryFn: () => api.journey(id) })

export const useVehicleTrace = (id: string) =>
  useQuery({ queryKey: ['vehicle', id, 'trace'], queryFn: () => api.vehicleTrace(id) })
